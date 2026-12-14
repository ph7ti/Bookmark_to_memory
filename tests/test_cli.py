"""Testes de integração da CLI `b2m`."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from typer.testing import CliRunner

from bookmark_memory.cli import app

runner = CliRunner()


def test_cli_init_status_and_classify_url(tmp_path: Path) -> None:
    data_dir = tmp_path / "b2m_data"

    res_init = runner.invoke(app, ["init", "--data-dir", str(data_dir)])
    assert res_init.exit_code == 0
    assert "Base inicializada" in res_init.stdout

    res_status = runner.invoke(app, ["status", "--data-dir", str(data_dir)])
    assert res_status.exit_code == 0
    assert "schema v1" in res_status.stdout

    res_classify = runner.invoke(
        app, ["classify-url", "http://192.168.0.10:8080/status?utm_source=x"]
    )
    assert res_classify.exit_code == 0
    assert "interno" in res_classify.stdout
    assert "http://192.168.0.10:8080/status" in res_classify.stdout


def test_cli_validate_roteiro_and_report(tmp_path: Path) -> None:
    roteiro_payload = {
        "schema_version": "roteiro.v1",
        "roteiro_id": "diag-dns-local",
        "version": 1,
        "title": "Diagnosticar resolução DNS local",
        "use_case": "diagnostico",
        "objective": "Coletar evidências de resolução DNS em host Linux.",
        "trust_state": "revisado",
        "privacy_class": "interno",
        "sources": [
            {
                "bookmark_id": "bm_dns",
                "snapshot_sha256": "d" * 64,
                "url": "https://wiki.archlinux.org/title/Domain_name_resolution",
                "captured_at": datetime(2026, 12, 14, 15, 0, tzinfo=UTC).isoformat(),
            }
        ],
        "steps": [
            {
                "order": 1,
                "id": "checar-resolv",
                "title": "Inspecionar resolvectl",
                "action": "Executar resolvectl status e registrar servidores ativos.",
                "expected_result": "Lista de servidores DNS configurados visível.",
                "verification": "Saída contém Current DNS Server.",
            }
        ],
        "global_verification": "Evidência de servidores e latência DNS coletada.",
    }
    roteiro_file = tmp_path / "roteiro.json"
    roteiro_file.write_text(json.dumps(roteiro_payload), encoding="utf-8")

    res_rot = runner.invoke(app, ["validate-roteiro", str(roteiro_file), "--markdown"])
    assert res_rot.exit_code == 0
    assert "Roteiro válido" in res_rot.stdout
    assert "# Diagnosticar resolução DNS local" in res_rot.stdout

    report_payload = {
        "schema_version": "relatorio.v1",
        "report_id": "rep-dns-1",
        "roteiro_id": "diag-dns-local",
        "roteiro_version": 1,
        "roteiro_hash": "e" * 64,
        "harness_name": "cli-harness",
        "environment": "lab-linux",
        "steps_executed": [{"step_id": "checar-resolv", "outcome": "executado_ok"}],
        "conclusao": "sucesso",
    }
    report_file = tmp_path / "report.json"
    report_file.write_text(json.dumps(report_payload), encoding="utf-8")

    res_rep = runner.invoke(app, ["validate-report", str(report_file)])
    assert res_rep.exit_code == 0
    assert "Relatório válido" in res_rep.stdout
