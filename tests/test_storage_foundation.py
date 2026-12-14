"""Testes da camada de persistência: SQLite, CAS imutável, triggers e invariantes."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from bookmark_memory.domain.contracts import (
    Provenance,
    RelatorioExecucao,
    RoteiroSpec,
    RoteiroStep,
    SourceReference,
    StepExecutionResult,
)
from bookmark_memory.domain.enums import (
    CaptureMethod,
    ExecutionOutcome,
    PrivacyClass,
    ProviderTier,
    RoteiroUseCase,
    StepOutcome,
    SynthesisTargetType,
    TrustState,
)
from bookmark_memory.domain.trust import TrustTransitionError
from bookmark_memory.storage.cas import ContentAddressedStore, SnapshotIntegrityError
from bookmark_memory.storage.database import Database
from bookmark_memory.storage.repository import FoundationRepository


@pytest.fixture
def repo(tmp_path: Path) -> FoundationRepository:
    db = Database(tmp_path / "memory.db")
    db.migrate()
    cas = ContentAddressedStore(tmp_path / "cas")
    return FoundationRepository(db, cas)


def test_cas_deduplicates_and_detects_corruption(tmp_path: Path) -> None:
    cas = ContentAddressedStore(tmp_path / "cas")
    payload = b"<html><body><h1>PostgreSQL Tuning</h1></body></html>"

    first = cas.put(payload)
    second = cas.put(payload)

    assert first.deduplicated is False
    assert second.deduplicated is True
    assert first.sha256 == second.sha256
    assert cas.get(first.sha256) == payload
    assert cas.verify(first.sha256) is True

    # Corrompe o arquivo em disco e confirma que a leitura detecta violação de integridade
    blob_file = cas.blob_path(first.sha256)
    import gzip

    blob_file.write_bytes(gzip.compress(b"conteudo adulterado", mtime=0))
    with pytest.raises(SnapshotIntegrityError):
        cas.get(first.sha256)
    assert cas.verify(first.sha256) is False


def test_multi_browser_idempotent_deltas_converge_to_single_bookmark(
    repo: FoundationRepository,
) -> None:
    """Critério de aceite (PROJECT.md §18): dois navegadores geram 1 favorito, não 2."""
    repo.register_source_profile(profile_id="chrome-desktop", kind="chromium", label="Chrome")
    repo.register_source_profile(profile_id="firefox-laptop", kind="firefox", label="Firefox")
    repo.register_source_profile(profile_id="mobile-export", kind="html_import", label="Mobile")

    r1 = repo.upsert_bookmark_delta(
        source_profile_id="chrome-desktop",
        browser_guid="chr-guid-101",
        url="https://www.postgresql.org/docs/current/wal.html?utm_source=feed#intro",
        title="WAL Documentation",
        folder_path="Infra/Postgres",
    )
    r2 = repo.upsert_bookmark_delta(
        source_profile_id="firefox-laptop",
        browser_guid="ffx-guid-999",
        url="https://postgresql.org/docs/current/wal.html",
        title="PostgreSQL WAL",
        folder_path="DB",
    )
    r3 = repo.upsert_bookmark_delta(
        source_profile_id="mobile-export",
        browser_guid="html-line-42",
        url="https://postgresql.org/docs/current/wal.html/",
        title="WAL",
        folder_path="Leitura",
    )

    assert r1.created_bookmark is True
    assert r2.created_bookmark is False
    assert r3.created_bookmark is False
    assert r1.bookmark_id == r2.bookmark_id == r3.bookmark_id

    stats = repo.get_stats()
    assert stats["bookmarks"] == 1
    assert stats["bookmark_source_refs"] == 3


def test_human_evaluation_tracks_explicit_origin(repo: FoundationRepository) -> None:
    repo.register_source_profile(profile_id="chrome-1", kind="chromium", label="Chrome")
    bm = repo.upsert_bookmark_delta(
        source_profile_id="chrome-1",
        browser_guid="g1",
        url="https://nginx.org/en/docs/",
        title="Nginx Docs",
    )
    repo.save_user_evaluation(
        bookmark_id=bm.bookmark_id,
        why_saved="Referência confiável para proxy reverso e timeouts.",
        confidence_level=5,
        still_relevant=True,
        personal_notes="Importado manualmente após revisão no Obsidian.",
        source_origin="obsidian_import:vault/infra/nginx.md",
    )
    saved = repo.get_user_evaluation(bm.bookmark_id)
    assert saved is not None
    assert saved["source_origin"] == "obsidian_import:vault/infra/nginx.md"
    assert saved["confidence_level"] == 5


def test_snapshots_and_syntheses_immutability_enforced_by_sqlite(
    repo: FoundationRepository,
) -> None:
    repo.register_source_profile(profile_id="chrome-1", kind="chromium", label="Chrome")
    bm = repo.upsert_bookmark_delta(
        source_profile_id="chrome-1",
        browser_guid="g1",
        url="https://sqlite.org/fts5.html",
        title="SQLite FTS5",
    )

    s1 = repo.record_snapshot(
        bookmark_id=bm.bookmark_id,
        raw_content=b"<html>FTS5 docs v1</html>",
        content_type="text/html",
        final_url="https://sqlite.org/fts5.html",
        capture_method=CaptureMethod.HTTP_GET,
    )
    # Segunda captura do mesmo conteúdo gera novo snapshot mas deduplica blob no CAS
    s2 = repo.record_snapshot(
        bookmark_id=bm.bookmark_id,
        raw_content=b"<html>FTS5 docs v1</html>",
        content_type="text/html",
        final_url="https://sqlite.org/fts5.html",
        capture_method=CaptureMethod.HTTP_GET,
    )
    assert s1.snapshot_id != s2.snapshot_id
    assert s1.content_sha256 == s2.content_sha256
    assert s2.deduplicated_blob is True

    # Trigger SQLite impede UPDATE e DELETE em snapshots
    with pytest.raises(sqlite3.IntegrityError, match="imutáveis"):
        with repo.db.transaction() as conn:
            conn.execute(
                "UPDATE snapshots SET final_url = 'https://evil' WHERE id = ?", (s1.snapshot_id,)
            )

    with pytest.raises(sqlite3.IntegrityError, match="imutáveis"):
        with repo.db.transaction() as conn:
            conn.execute("DELETE FROM snapshots WHERE id = ?", (s1.snapshot_id,))

    # Duas sínteses de modelos diferentes são preservadas e comparáveis (PROJECT.md §18)
    prov_local = Provenance(
        provider="ollama",
        provider_tier=ProviderTier.LOCAL,
        model="lfm2.5-7b",
        quantization="Q4_K_M",
        prompt_version="syn-v1",
        temperature=0.1,
        source_hashes=[s1.content_sha256],
    )
    prov_remote = Provenance(
        provider="openai",
        provider_tier=ProviderTier.REMOTO_PUBLICO,
        model="gpt-4.1-mini",
        prompt_version="syn-v1",
        temperature=0.1,
        source_hashes=[s1.content_sha256],
    )
    syn1_id, v1 = repo.record_synthesis_version(
        target_type=SynthesisTargetType.BOOKMARK,
        target_id=bm.bookmark_id,
        summary_md="Resumo gerado pelo modelo local.",
        provenance=prov_local,
    )
    syn2_id, v2 = repo.record_synthesis_version(
        target_type=SynthesisTargetType.BOOKMARK,
        target_id=bm.bookmark_id,
        summary_md="Resumo gerado pelo modelo remoto.",
        provenance=prov_remote,
    )
    assert (v1, v2) == (1, 2)
    assert syn1_id != syn2_id

    history = repo.list_syntheses(SynthesisTargetType.BOOKMARK, bm.bookmark_id)
    assert len(history) == 2
    assert [h["model"] for h in history] == ["lfm2.5-7b", "gpt-4.1-mini"]

    # Trigger SQLite impede sobrescrever síntese
    with pytest.raises(sqlite3.IntegrityError, match="versionadas"):
        with repo.db.transaction() as conn:
            conn.execute("UPDATE syntheses SET summary_md = 'alterado' WHERE id = ?", (syn1_id,))


def test_roteiro_lifecycle_and_cryptographic_execution_validation(
    repo: FoundationRepository,
) -> None:
    """Valida ciclo completo: criação -> revisão -> bloqueio manual -> relatório -> v2 rebaixa."""
    repo.register_source_profile(profile_id="chrome-1", kind="chromium", label="Chrome")
    bm = repo.upsert_bookmark_delta(
        source_profile_id="chrome-1",
        browser_guid="g-systemd",
        url="https://freedesktop.org/software/systemd/man/systemd.service.html",
        title="systemd.service",
    )
    snap = repo.record_snapshot(
        bookmark_id=bm.bookmark_id,
        raw_content=b"<html>systemd.service manual</html>",
        content_type="text/html",
        final_url="https://freedesktop.org/software/systemd/man/systemd.service.html",
    )

    spec_v1 = RoteiroSpec(
        roteiro_id="restart-systemd-safe",
        version=1,
        title="Reiniciar serviço systemd com verificação",
        use_case=RoteiroUseCase.MANUTENCAO,
        objective="Reiniciar daemon verificando saúde e rollback de unit.",
        trust_state=TrustState.SINTETIZADO,
        privacy_class=PrivacyClass.INTERNO,
        sources=[
            SourceReference(
                bookmark_id=bm.bookmark_id,
                snapshot_sha256=snap.content_sha256,
                url="https://freedesktop.org/software/systemd/man/systemd.service.html",
                captured_at=datetime.now(UTC),
            )
        ],
        steps=[
            RoteiroStep(
                order=1,
                id="validar-unit",
                title="Validar sintaxe da unit",
                action="Executar systemd-analyze verify no arquivo da unit.",
                expected_result="Nenhum erro sintático retornado.",
                verification="Código de saída igual a zero.",
            )
        ],
        global_verification="Serviço ativo e saudável em systemctl status.",
        provenance=Provenance(
            provider="ollama",
            provider_tier=ProviderTier.LOCAL,
            model="lfm2.5-7b",
            prompt_version="rot-v1",
            temperature=0.1,
            source_hashes=[snap.content_sha256],
        ),
    )

    _, v1_hash = repo.save_roteiro_version(spec_v1, authored_by_human=False)
    row_v1 = repo.get_roteiro_version("restart-systemd-safe", 1)
    assert row_v1 is not None
    assert row_v1["trust_state"] == TrustState.SINTETIZADO.value

    # Revisão humana muda para revisado
    new_state = repo.transition_roteiro_trust_state(
        roteiro_id="restart-systemd-safe",
        version=1,
        target_state=TrustState.REVISADO,
    )
    assert new_state == TrustState.REVISADO

    # Promoção direta para validado_em_execucao é bloqueada
    with pytest.raises(TrustTransitionError):
        repo.transition_roteiro_trust_state(
            roteiro_id="restart-systemd-safe",
            version=1,
            target_state=TrustState.VALIDADO_EM_EXECUCAO,
        )

    # Relatório com hash errado é anexado mas NÃO promove
    bad_hash_report = RelatorioExecucao(
        report_id="rep-mismatch",
        roteiro_id="restart-systemd-safe",
        roteiro_version=1,
        roteiro_hash="0" * 64,
        harness_name="runner",
        environment="homelab",
        steps_executed=[
            StepExecutionResult(step_id="validar-unit", outcome=StepOutcome.EXECUTADO_OK)
        ],
        conclusao=ExecutionOutcome.SUCESSO,
    )
    res_bad = repo.ingest_execution_report(bad_hash_report)
    assert res_bad.hash_matched is False
    assert res_bad.promoted is False
    assert res_bad.resulting_trust_state == TrustState.REVISADO

    # Relatório com hash exato e sucesso PROMOVE para validado_em_execucao
    good_report = RelatorioExecucao(
        report_id="rep-ok",
        roteiro_id="restart-systemd-safe",
        roteiro_version=1,
        roteiro_hash=v1_hash,
        harness_name="runner",
        environment="homelab",
        steps_executed=[
            StepExecutionResult(step_id="validar-unit", outcome=StepOutcome.EXECUTADO_OK)
        ],
        conclusao=ExecutionOutcome.SUCESSO,
    )
    res_good = repo.ingest_execution_report(good_report)
    assert res_good.hash_matched is True
    assert res_good.promoted is True
    assert res_good.resulting_trust_state == TrustState.VALIDADO_EM_EXECUCAO

    # Trigger SQLite garante que execution_reports é append-only
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with repo.db.transaction() as conn:
            conn.execute("UPDATE execution_reports SET conclusao = 'falha' WHERE id = 'rep-ok'")

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with repo.db.transaction() as conn:
            conn.execute("DELETE FROM execution_reports WHERE id = 'rep-ok'")

    # Publicar v2 após edição humana NÃO herda validado_em_execucao (nasce em revisado)
    spec_v2 = spec_v1.model_copy(
        update={
            "version": 2,
            "objective": "Reiniciar daemon com checagem adicional de journalctl.",
            "trust_state": TrustState.REVISADO,
        }
    )
    _, v2_hash = repo.save_roteiro_version(spec_v2, authored_by_human=True)
    assert v2_hash != v1_hash
    row_v2 = repo.get_roteiro_version("restart-systemd-safe", 2)
    assert row_v2 is not None
    assert row_v2["trust_state"] == TrustState.REVISADO.value
