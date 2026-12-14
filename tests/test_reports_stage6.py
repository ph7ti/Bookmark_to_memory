"""Testes da Etapa 6 — Ingestão de relatórios externos, auditoria e feedback operacional."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from bookmark_memory.cli import app
from bookmark_memory.domain.contracts import RoteiroSpec, RoteiroStep, SourceReference
from bookmark_memory.domain.enums import (
    CaptureMethod,
    ExecutionOutcome,
    PrivacyClass,
    RoteiroUseCase,
    TrustState,
)
from bookmark_memory.reports.service import (
    ReportAlreadyExistsError,
    ingest_report_file,
    list_execution_reports,
    render_feedback_markdown,
    summarize_roteiro_feedback,
)
from bookmark_memory.storage.cas import ContentAddressedStore
from bookmark_memory.storage.database import Database
from bookmark_memory.storage.repository import FoundationRepository

runner = CliRunner()


@pytest.fixture
def seeded_roteiro(tmp_path: Path) -> tuple[FoundationRepository, str, str]:
    db = Database(tmp_path / "memory.db")
    db.migrate()
    cas = ContentAddressedStore(tmp_path / "cas")
    repo = FoundationRepository(db, cas)
    repo.register_source_profile(profile_id="chrome", kind="chromium", label="Chrome")

    bm = repo.upsert_bookmark_delta(
        source_profile_id="chrome",
        browser_guid="g-1",
        url="https://docs.example.org/nginx-reload",
        title="Nginx Reload",
    )
    snap = repo.record_snapshot(
        bookmark_id=bm.bookmark_id,
        raw_content=b"<html><body>Test with nginx -t before systemctl reload nginx.</body></html>",
        content_type="text/html",
        final_url="https://docs.example.org/nginx-reload",
        capture_method=CaptureMethod.HTTP_GET,
    )

    spec = RoteiroSpec(
        roteiro_id="nginx-safe-reload",
        version=1,
        title="Recarregar Nginx sem derrubar tráfego",
        use_case=RoteiroUseCase.MANUTENCAO,
        objective="Validar configuração e recarregar Nginx com segurança.",
        trust_state=TrustState.REVISADO,
        privacy_class=PrivacyClass.INTERNO,
        sources=[
            SourceReference(
                bookmark_id=bm.bookmark_id,
                snapshot_sha256=snap.content_sha256,
                url="https://docs.example.org/nginx-reload",
                captured_at=datetime.now(UTC),
            )
        ],
        steps=[
            RoteiroStep(
                order=1,
                id="validar-conf",
                title="Testar sintaxe Nginx",
                action="Executar nginx -t no servidor alvo.",
                expected_result="syntax is ok / test is successful.",
                verification="Código de saída 0.",
            ),
            RoteiroStep(
                order=2,
                id="reload-nginx",
                title="Recarregar daemon",
                action="Executar systemctl reload nginx.",
                expected_result="Workers recarregados sem queda de conexões.",
                verification="systemctl is-active nginx retorna active.",
            ),
        ],
        global_verification="HTTP 200 nos endpoints de healthcheck após reload.",
    )
    _, content_hash = repo.save_roteiro_version(spec, authored_by_human=True)
    return repo, "nginx-safe-reload", content_hash


def _write_report(
    path: Path,
    *,
    report_id: str,
    roteiro_id: str,
    roteiro_hash: str,
    conclusao: str,
    executed_at: str,
    deviations: list[str] | None = None,
    corrections: list[str] | None = None,
    as_yaml: bool = False,
) -> Path:
    payload = {
        "schema_version": "relatorio.v1",
        "report_id": report_id,
        "roteiro_id": roteiro_id,
        "roteiro_version": 1,
        "roteiro_hash": roteiro_hash,
        "harness_name": "ansible-runner",
        "harness_version": "1.2.0",
        "environment": "homelab-edge-01",
        "executed_at": executed_at,
        "steps_executed": [
            {"step_id": "validar-conf", "outcome": "executado_ok"},
            {"step_id": "reload-nginx", "outcome": "executado_ok"},
        ],
        "deviations": deviations or [],
        "corrections_applied": corrections or [],
        "conclusao": conclusao,
    }
    if as_yaml:
        path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_ingest_reports_audit_history_and_feedback_signals(
    seeded_roteiro: tuple[FoundationRepository, str, str],
    tmp_path: Path,
) -> None:
    repo, r_id, r_hash = seeded_roteiro

    # 1. Relatório YAML com hash divergente é anexado mas NÃO promove
    f_mismatch = _write_report(
        tmp_path / "rep1.yaml",
        report_id="rep-001",
        roteiro_id=r_id,
        roteiro_hash="0" * 64,
        conclusao="sucesso",
        executed_at="2026-12-14T10:00:00+00:00",
        as_yaml=True,
    )
    res1 = ingest_report_file(repo, f_mismatch)
    assert res1.hash_matched is False
    assert res1.promoted is False
    assert res1.resulting_trust_state == TrustState.REVISADO

    # 2. Duplicata de report_id é rejeitada com erro claro
    with pytest.raises(ReportAlreadyExistsError):
        ingest_report_file(repo, f_mismatch)

    # 3. Relatório JSON com hash exato e sucesso_com_desvios promove para validado_em_execucao
    f_ok = _write_report(
        tmp_path / "rep2.json",
        report_id="rep-002",
        roteiro_id=r_id,
        roteiro_hash=r_hash,
        conclusao="sucesso_com_desvios",
        executed_at="2026-12-14T11:00:00+00:00",
        deviations=["Unit precisou de sudo explícito"],
        corrections=["Adicionado sudo antes de systemctl reload nginx"],
    )
    res2 = ingest_report_file(repo, f_ok)
    assert res2.hash_matched is True
    assert res2.promoted is True
    assert res2.resulting_trust_state == TrustState.VALIDADO_EM_EXECUCAO

    # 4. Execução posterior que falha é anexada e aciona alerta de degradação no feedback
    f_fail = _write_report(
        tmp_path / "rep3.json",
        report_id="rep-003",
        roteiro_id=r_id,
        roteiro_hash=r_hash,
        conclusao="falha",
        executed_at="2026-12-14T12:00:00+00:00",
    )
    res3 = ingest_report_file(repo, f_fail)
    assert res3.hash_matched is True
    assert res3.promoted is False

    history = list_execution_reports(repo, roteiro_id=r_id)
    assert [h.report_id for h in history] == ["rep-003", "rep-002", "rep-001"]

    fb = summarize_roteiro_feedback(repo, r_id)
    assert fb.total_reports == 3
    assert fb.matched_hash_reports == 2
    assert fb.mismatched_hash_reports == 1
    assert fb.success_with_deviations_count == 1
    assert fb.failure_or_abort_count == 1
    assert fb.latest_outcome == ExecutionOutcome.FALHA
    assert fb.needs_attention is True
    assert len(fb.attention_reasons) == 3
    assert "Unit precisou de sudo explícito" in fb.deviations
    assert "Adicionado sudo antes de systemctl reload nginx" in fb.corrections_applied

    md = render_feedback_markdown(fb)
    assert "## Pontos de atenção" in md
    assert "Unit precisou de sudo explícito" in md


def test_cli_report_commands_end_to_end(
    seeded_roteiro: tuple[FoundationRepository, str, str],
    tmp_path: Path,
) -> None:
    repo, r_id, r_hash = seeded_roteiro
    data_dir = repo.db.db_path.parent

    rep_file = _write_report(
        tmp_path / "cli_rep.json",
        report_id="rep-cli-1",
        roteiro_id=r_id,
        roteiro_hash=r_hash,
        conclusao="sucesso",
        executed_at="2026-12-14T13:00:00+00:00",
    )

    res_ing = runner.invoke(app, ["report", "ingest", str(rep_file), "--data-dir", str(data_dir)])
    assert res_ing.exit_code == 0
    assert "validado_em_execucao" in res_ing.stdout

    res_list = runner.invoke(
        app, ["report", "list", "--roteiro-id", r_id, "--data-dir", str(data_dir)]
    )
    assert res_list.exit_code == 0
    assert "rep-cli-1" in res_list.stdout

    res_fb = runner.invoke(
        app, ["report", "feedback", r_id, "--markdown", "--data-dir", str(data_dir)]
    )
    assert res_fb.exit_code == 0
    assert "validado_em_execucao" in res_fb.stdout
