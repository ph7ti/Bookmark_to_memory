"""Testes da Etapa 7 — API local segura em 127.0.0.1, fluxo completo e invariantes da extensão."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from bookmark_memory.api.app import create_app
from bookmark_memory.api.security import load_or_create_local_token
from bookmark_memory.cli import app as cli_app
from bookmark_memory.domain.contracts import (
    Provenance,
    RoteiroSpec,
    RoteiroStep,
    SourceReference,
)
from bookmark_memory.domain.enums import (
    PrivacyClass,
    ProviderTier,
    RoteiroUseCase,
    TrustState,
)

cli_runner = CliRunner()
TEST_TOKEN = "local-test-token-with-sufficient-length-123456"
CHROME_ORIGIN = "chrome-extension://" + "a" * 32


def test_local_api_security_blocks_dns_rebinding_bad_origin_and_missing_token(
    tmp_path: Path,
) -> None:
    token1 = load_or_create_local_token(tmp_path)
    token2 = load_or_create_local_token(tmp_path)
    assert token1 == token2
    assert len(token1) >= 32

    app = create_app(tmp_path, api_token=TEST_TOKEN)
    client = TestClient(app)

    # /health responde sem token em host permitido
    assert client.get("/health").status_code == 200

    # /v1/status exige Bearer token
    assert client.get("/v1/status").status_code == 401
    assert (
        client.get("/v1/status", headers={"Authorization": "Bearer wrong-token"}).status_code == 401
    )

    # Proteção contra DNS rebinding (Host externo)
    assert (
        client.get(
            "/v1/status",
            headers={
                "Host": "evil.attacker.com",
                "Authorization": f"Bearer {TEST_TOKEN}",
            },
        ).status_code
        == 403
    )

    # Proteção contra Origin de página web arbitrária
    assert (
        client.get(
            "/v1/status",
            headers={
                "Origin": "https://evil.example.com",
                "Authorization": f"Bearer {TEST_TOKEN}",
            },
        ).status_code
        == 403
    )

    # Origin de extensão Chromium + token válido funcionam com CORS
    ok = client.get(
        "/v1/status",
        headers={
            "Origin": CHROME_ORIGIN,
            "Authorization": f"Bearer {TEST_TOKEN}",
        },
    )
    assert ok.status_code == 200
    assert ok.headers.get("access-control-allow-origin") == CHROME_ORIGIN
    assert ok.json()["schema_version"] == 2


def test_local_api_end_to_end_extension_and_harness_workflow(tmp_path: Path) -> None:
    app = create_app(tmp_path, api_token=TEST_TOKEN)
    client = TestClient(app)
    auth = {"Authorization": f"Bearer {TEST_TOKEN}", "Origin": CHROME_ORIGIN}

    # 1. Extensão Chromium + Firefox enviam deltas para a mesma URL -> 1 bookmark canônico
    r_chr = client.post(
        "/v1/bookmarks/deltas",
        headers=auth,
        json={
            "profile_id": "chrome-main",
            "profile_kind": "chromium",
            "profile_label": "Chrome Desktop",
            "items": [
                {
                    "browser_guid": "101",
                    "url": "https://docs.example.org/sqlite-wal?utm_source=x",
                    "title": "SQLite WAL",
                    "folder_path": "Infra/SQLite",
                }
            ],
        },
    )
    assert r_chr.status_code == 200
    assert r_chr.json()["created"] == 1
    bm_id = r_chr.json()["items"][0]["bookmark_id"]

    r_ffx = client.post(
        "/v1/bookmarks/deltas",
        headers=auth,
        json={
            "profile_id": "firefox-lap",
            "profile_kind": "firefox",
            "profile_label": "Firefox",
            "items": [
                {
                    "browser_guid": "ff-abc",
                    "url": "https://docs.example.org/sqlite-wal",
                    "title": "SQLite WAL Guide",
                    "folder_path": "DB",
                }
            ],
        },
    )
    assert r_ffx.status_code == 200
    assert r_ffx.json()["created"] == 0
    assert r_ffx.json()["updated"] == 1

    # 2. Captura manual explícita da aba ativa (`browser_tab_manual`)
    snap_res = client.post(
        f"/v1/bookmarks/{bm_id}/snapshot-manual",
        headers=auth,
        json={
            "final_url": "https://docs.example.org/sqlite-wal",
            "html": (
                "<html><head><title>SQLite WAL Guide</title></head>"
                "<body><article><p>Use PRAGMA journal_mode = WAL and busy_timeout = 5000 "
                "for concurrent readers in SQLite.</p></article></body></html>"
            ),
        },
    )
    assert snap_res.status_code == 200
    snap_sha = snap_res.json()["content_sha256"]
    assert snap_res.json()["capture_method"] == "browser_tab_manual"

    # 3. Curadoria humana + tópico
    assert (
        client.put(
            f"/v1/bookmarks/{bm_id}/evaluation",
            headers=auth,
            json={
                "why_saved": "Referência oficial de WAL",
                "confidence_level": 5,
                "personal_notes": "Usar busy_timeout=5000.",
            },
        ).status_code
        == 200
    )
    assert client.post("/v1/topics", headers=auth, json={"name": "SQLite"}).status_code == 200
    assert (
        client.post(
            f"/v1/bookmarks/{bm_id}/topics",
            headers=auth,
            json={"topic_slug": "sqlite"},
        ).status_code
        == 200
    )

    # 4. Busca FTS5 encontra o favorito capturado manualmente
    search_res = client.get("/v1/search?q=journal_mode&topic=sqlite", headers=auth)
    assert search_res.status_code == 200
    assert search_res.json()["count"] == 1
    assert search_res.json()["hits"][0]["bookmark_id"] == bm_id

    # 5. Processamento seletivo (extração apenas dos IDs selecionados)
    proc_res = client.post(
        "/v1/bookmarks/process",
        headers=auth,
        json={
            "bookmark_ids": [bm_id],
            "capture": False,
            "extract": True,
            "run_catalog": False,
        },
    )
    assert proc_res.status_code == 200
    assert proc_res.json()["processed"] == 1

    # 6. Roteiro: revisão via API (sintetizado -> revisado) e relatório via POST /v1/reports
    repo = app.state.repo
    spec = RoteiroSpec(
        roteiro_id="enable-sqlite-wal",
        version=1,
        title="Habilitar WAL no SQLite",
        use_case=RoteiroUseCase.MANUTENCAO,
        objective="Ativar WAL e busy_timeout na base SQLite local.",
        trust_state=TrustState.SINTETIZADO,
        privacy_class=PrivacyClass.PUBLICO,
        sources=[
            SourceReference(
                bookmark_id=bm_id,
                snapshot_sha256=snap_sha,
                url="https://docs.example.org/sqlite-wal",
                captured_at=datetime.now(UTC),
            )
        ],
        steps=[
            RoteiroStep(
                order=1,
                id="set-wal",
                title="Ativar WAL",
                action="Executar PRAGMA journal_mode = WAL.",
                expected_result="Retorna wal.",
                verification="Consultar PRAGMA journal_mode.",
            )
        ],
        global_verification="Banco operando em modo WAL.",
        provenance=Provenance(
            provider="llama.cpp",
            provider_tier=ProviderTier.LOCAL,
            model="qwen3-4b",
            prompt_version="rot-v1",
            temperature=0.1,
            source_hashes=[snap_sha],
        ),
    )
    _, r_hash = repo.save_roteiro_version(spec, authored_by_human=False)

    rev_res = client.post("/v1/roteiros/enable-sqlite-wal/review", headers=auth)
    assert rev_res.status_code == 200
    assert rev_res.json()["trust_state"] == "revisado"

    rep_res = client.post(
        "/v1/reports",
        headers=auth,
        json={
            "schema_version": "relatorio.v1",
            "report_id": "rep-api-1",
            "roteiro_id": "enable-sqlite-wal",
            "roteiro_version": 1,
            "roteiro_hash": r_hash,
            "harness_name": "local-harness",
            "environment": "dev-linux",
            "steps_executed": [{"step_id": "set-wal", "outcome": "executado_ok"}],
            "conclusao": "sucesso",
        },
    )
    assert rep_res.status_code == 200
    assert rep_res.json()["promoted"] is True
    assert rep_res.json()["resulting_trust_state"] == "validado_em_execucao"


def test_cli_serve_rejects_non_loopback_host() -> None:
    res = cli_runner.invoke(cli_app, ["serve", "--host", "0.0.0.0"])
    assert res.exit_code == 1
    assert "loopback" in res.stdout


def test_extension_manifest_and_zero_ai_keys_invariant() -> None:
    ext_dir = Path(__file__).resolve().parents[1] / "extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))

    assert manifest["manifest_version"] == 3
    assert "bookmarks" in manifest["permissions"]
    assert "gecko" in manifest["browser_specific_settings"]
    assert set(manifest["host_permissions"]) == {
        "http://127.0.0.1/*",
        "http://localhost/*",
    }

    # Critério de aceite (§18): nenhuma credencial de provedor de IA nos arquivos da extensão
    for js_file in (ext_dir / "src").glob("*.js"):
        content = js_file.read_text(encoding="utf-8").lower()
        assert "openai.com" not in content
        assert "anthropic.com" not in content
        assert "deepseek.com" not in content
