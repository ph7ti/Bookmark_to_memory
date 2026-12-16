"""Testes para assinatura HMAC-SHA256, modo LAN RFC1918, extensão embutida e app desktop."""

from __future__ import annotations

import json
import socket
import time
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from bookmark_memory.ai.providers import list_available_models
from bookmark_memory.api.app import create_app
from bookmark_memory.api.security import (
    compute_request_signature,
    is_allowed_host,
    load_or_create_signing_key,
    verify_hmac_signature,
)
from bookmark_memory.desktop.app import DesktopController, build_tray_icon_image
from bookmark_memory.desktop.autostart import (
    is_autostart_enabled,
    linux_autostart_file,
    set_autostart,
)
from bookmark_memory.desktop.extension_installer import (
    deploy_bundled_extension,
    locate_bundled_extension,
)
from bookmark_memory.desktop.server_thread import LocalServerThread
from bookmark_memory.desktop.settings import (
    DesktopSettings,
    list_saved_env_keys,
    load_desktop_settings,
    load_local_env,
    save_desktop_settings,
    set_local_env_var,
)


def _hmac_headers(
    signing_key: str,
    method: str,
    path_with_query: str,
    body: bytes = b"",
    *,
    timestamp: int | None = None,
) -> dict[str, str]:
    ts = str(int(time.time()) if timestamp is None else timestamp)
    sig = compute_request_signature(
        signing_key,
        method=method,
        path_and_query=path_with_query,
        timestamp=ts,
        body=body,
    )
    return {
        "X-B2M-Timestamp": ts,
        "X-B2M-Signature": sig,
    }


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_hmac_signature_roundtrip_and_tamper_detection(tmp_path: Path) -> None:
    key = load_or_create_signing_key(tmp_path)
    assert len(key) >= 32
    assert load_or_create_signing_key(tmp_path) == key

    ts = str(int(time.time()))
    body = b'{"urls":["https://example.com"]}'
    sig = compute_request_signature(
        key,
        method="POST",
        path_and_query="/v1/bookmarks/process",
        timestamp=ts,
        body=body,
    )

    assert (
        verify_hmac_signature(
            key,
            method="POST",
            path_and_query="/v1/bookmarks/process",
            timestamp=ts,
            body=body,
            provided_signature=sig,
        )
        is True
    )
    # Corpo adulterado deve falhar
    assert (
        verify_hmac_signature(
            key,
            method="POST",
            path_and_query="/v1/bookmarks/process",
            timestamp=ts,
            body=b"{}",
            provided_signature=sig,
        )
        is False
    )
    # Método adulterado deve falhar
    assert (
        verify_hmac_signature(
            key,
            method="GET",
            path_and_query="/v1/bookmarks/process",
            timestamp=ts,
            body=body,
            provided_signature=sig,
        )
        is False
    )
    # Timestamp antigo (> 300s) deve falhar (proteção anti-replay)
    old_ts = str(int(time.time()) - 400)
    old_sig = compute_request_signature(
        key,
        method="POST",
        path_and_query="/v1/bookmarks/process",
        timestamp=old_ts,
        body=body,
    )
    assert (
        verify_hmac_signature(
            key,
            method="POST",
            path_and_query="/v1/bookmarks/process",
            timestamp=old_ts,
            body=body,
            provided_signature=old_sig,
        )
        is False
    )
    # Chave errada deve falhar
    assert (
        verify_hmac_signature(
            "wrong-key",
            method="POST",
            path_and_query="/v1/bookmarks/process",
            timestamp=ts,
            body=body,
            provided_signature=sig,
        )
        is False
    )


def test_api_accepts_hmac_auth_without_bearer_token(tmp_path: Path) -> None:
    app = create_app(tmp_path)
    signing_key = app.state.signing_key

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # Sem autenticação -> 401
        r_unauth = client.get("/v1/ai/routing")
        assert r_unauth.status_code == 401

        # Com assinatura HMAC válida -> 200 (sem Bearer token!)
        headers = _hmac_headers(signing_key, "GET", "/v1/ai/routing")
        r_ok = client.get("/v1/ai/routing", headers=headers)
        assert r_ok.status_code == 200
        assert "routing" in r_ok.json()

        # PUT com body assinado -> 200
        payload = {"catalog": None, "synthesis": None, "roteiro": None}
        raw_body = json.dumps(payload).encode("utf-8")
        put_headers = {
            "Content-Type": "application/json",
            **_hmac_headers(signing_key, "PUT", "/v1/ai/routing", raw_body),
        }
        r_put = client.put("/v1/ai/routing", content=raw_body, headers=put_headers)
        assert r_put.status_code == 200

        # Assinatura inválida -> 401
        bad_headers = {
            "X-B2M-Timestamp": str(int(time.time())),
            "X-B2M-Signature": "0" * 64,
        }
        r_bad = client.get("/v1/ai/routing", headers=bad_headers)
        assert r_bad.status_code == 401


def test_lan_host_validation_allows_rfc1918_and_blocks_public_hosts(tmp_path: Path) -> None:
    # Padrão (allow_lan=False): bloqueia IP de LAN
    assert is_allowed_host("127.0.0.1:8765", allow_lan=False) is True
    assert is_allowed_host("192.168.0.50:8765", allow_lan=False) is False

    # Modo LAN (allow_lan=True): aceita RFC1918, mas continua bloqueando público/DNS rebinding
    assert is_allowed_host("192.168.0.50:8765", allow_lan=True) is True
    assert is_allowed_host("10.0.1.20:8765", allow_lan=True) is True
    assert is_allowed_host("172.16.5.9:8765", allow_lan=True) is True
    assert is_allowed_host("8.8.8.8:8765", allow_lan=True) is False
    assert is_allowed_host("evil.com:8765", allow_lan=True) is False

    app_lan = create_app(tmp_path, allow_lan=True)
    signing_key = app_lan.state.signing_key
    with TestClient(app_lan, base_url="http://192.168.0.50:8765") as client:
        r_lan = client.get("/health", headers=_hmac_headers(signing_key, "GET", "/health"))
        assert r_lan.status_code == 200

        r_evil = client.get(
            "/health",
            headers={"Host": "evil.com", **_hmac_headers(signing_key, "GET", "/health")},
        )
        assert r_evil.status_code == 403


def test_deploy_bundled_extension_injects_hmac_key_and_no_ai_secrets(tmp_path: Path) -> None:
    # Grava um segredo de IA no .env local para provar que NÃO vaza para a extensão
    set_local_env_var(tmp_path, "B2M_AI_API_KEY", "super-secret-llm-key-123")

    bundled = locate_bundled_extension()
    assert (bundled / "manifest.json").is_file()

    info = deploy_bundled_extension(
        tmp_path,
        service_url="http://127.0.0.1:8765",
    )
    assert info.target_dir == tmp_path / "installed_extension"
    assert (info.target_dir / "manifest.json").is_file()
    assert info.files_copied >= 6
    assert len(info.signing_key_fingerprint) == 12

    signing_js = (info.target_dir / "src" / "signing_config.js").read_text(encoding="utf-8")
    expected_key = load_or_create_signing_key(tmp_path)
    assert "export const BUNDLED_CONFIG" in signing_js
    assert '"serviceUrl": "http://127.0.0.1:8765"' in signing_js
    assert f'"signingKey": "{expected_key}"' in signing_js
    # Garante que nenhuma chave de provedor de IA foi copiada para a extensão
    for ext_file in info.target_dir.rglob("*"):
        if ext_file.is_file():
            content = ext_file.read_text(encoding="utf-8", errors="ignore")
            assert "super-secret-llm-key-123" not in content


def test_desktop_settings_env_and_linux_autostart(tmp_path: Path) -> None:
    # Configurações desktop
    settings = DesktopSettings(port=8899, allow_lan=True, autostart=True)
    save_desktop_settings(tmp_path, settings)
    reloaded = load_desktop_settings(tmp_path)
    assert reloaded.port == 8899
    assert reloaded.allow_lan is True
    assert reloaded.effective_bind_host() == "0.0.0.0"

    # .env local (múltiplas chaves selecionáveis)
    set_local_env_var(tmp_path, "B2M_TEST_KEY", "abc123")
    set_local_env_var(tmp_path, "OPENAI_API_KEY", "sk-test-9999")
    loaded_env = load_local_env(tmp_path, inject_os_environ=False)
    assert loaded_env["B2M_TEST_KEY"] == "abc123"
    assert list_saved_env_keys(tmp_path) == ["B2M_TEST_KEY", "OPENAI_API_KEY"]

    # Autostart Linux em diretório temporário
    autostart_dir = tmp_path / "autostart"
    assert is_autostart_enabled(autostart_dir=autostart_dir) is False
    set_autostart(True, command="/usr/local/bin/Bookmark_to_memory", autostart_dir=autostart_dir)
    assert is_autostart_enabled(autostart_dir=autostart_dir) is True
    desktop_entry = linux_autostart_file(autostart_dir).read_text(encoding="utf-8")
    assert "Exec=/usr/local/bin/Bookmark_to_memory" in desktop_entry
    set_autostart(False, autostart_dir=autostart_dir)
    assert is_autostart_enabled(autostart_dir=autostart_dir) is False


def test_list_available_models_parses_openai_and_sends_auth_header() -> None:
    captured_headers: dict[str, str] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {"id": "qwen3.5-4b", "object": "model"},
                    {"id": "qwen3.5-9b", "object": "model"},
                    {"id": "qwen3.5-4b", "object": "model"},
                ],
            },
        )

    transport = httpx.MockTransport(_handler)
    with httpx.Client(base_url="http://127.0.0.1:8082/v1", transport=transport) as client:
        models = list_available_models(
            "http://127.0.0.1:8082/v1",
            api_key="my-test-key",
            client=client,
        )

    assert models == ["qwen3.5-4b", "qwen3.5-9b"]
    assert captured_headers.get("authorization") == "Bearer my-test-key"


def test_local_server_thread_works_when_stdout_stderr_are_none(
    tmp_path: Path, monkeypatch: object
) -> None:
    """Garante compatibilidade com PyInstaller --windowed no Windows (sys.stdout/stderr = None)."""
    import sys

    monkeypatch.setattr(sys, "stdout", None)  # type: ignore[attr-defined]
    monkeypatch.setattr(sys, "stderr", None)  # type: ignore[attr-defined]

    port = _find_free_port()
    server = LocalServerThread(tmp_path, host="127.0.0.1", port=port, allow_lan=False)
    try:
        assert server.start(wait_seconds=5.0) is True
        assert server.is_running is True
    finally:
        server.stop()


def test_local_server_thread_and_desktop_controller_lifecycle(tmp_path: Path) -> None:
    port = _find_free_port()
    server = LocalServerThread(tmp_path, host="127.0.0.1", port=port, allow_lan=False)
    try:
        assert server.start(wait_seconds=5.0) is True
        assert server.is_running is True
        signing_key = load_or_create_signing_key(tmp_path)
        resp = httpx.get(
            f"http://127.0.0.1:{port}/health",
            headers=_hmac_headers(signing_key, "GET", "/health"),
            timeout=3.0,
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
    finally:
        server.stop()
    assert server.is_running is False

    # Testa o ícone gerado em memória e o DesktopController
    img = build_tray_icon_image(64)
    assert img.size == (64, 64)

    ctrl = DesktopController(tmp_path / "ctrl_data")
    ctrl_port = _find_free_port()
    try:
        ctrl.bootstrap(port=ctrl_port)
        assert ctrl.server is not None and ctrl.server.is_running is True
        assert ctrl.extension_info is not None
        assert (ctrl.extension_info.target_dir / "src" / "signing_config.js").is_file()
        stats = ctrl.get_db_stats()
        assert stats["bookmarks"] == 0
        # Garante que get_db_stats lê corretamente o memory.db criado pela API
        assert (ctrl.data_dir / "memory.db").is_file()

        # Insere um favorito via API HMAC e valida Explorar Memória + exportação Markdown
        signing_key = load_or_create_signing_key(ctrl.data_dir)
        delta_body = json.dumps(
            {
                "profile_id": "test-prof",
                "profile_kind": "chromium",
                "profile_label": "Test",
                "items": [
                    {
                        "browser_guid": "g1",
                        "url": "https://example.org/guia-sqlite",
                        "title": "Guia SQLite FTS5",
                        "folder_path": "Dev/DB",
                    }
                ],
            }
        ).encode("utf-8")
        r_delta = httpx.post(
            f"http://127.0.0.1:{ctrl_port}/v1/bookmarks/deltas",
            content=delta_body,
            headers={
                "Content-Type": "application/json",
                **_hmac_headers(signing_key, "POST", "/v1/bookmarks/deltas", delta_body),
            },
            timeout=5.0,
        )
        assert r_delta.status_code == 200

        listed = ctrl.list_bookmarks_for_explorer("SQLite")
        assert len(listed) == 1
        bm_id = listed[0]["bookmark_id"]

        detail = ctrl.get_bookmark_detail(bm_id)
        assert detail["title"] == "Guia SQLite FTS5"
        assert detail["normalized_url"] == "https://example.org/guia-sqlite"

        export_dir, exported_count = ctrl.export_all_markdown(tmp_path / "md_out")
        assert exported_count == 1
        md_files = list(export_dir.glob("*.md"))
        assert len(md_files) == 1
        assert "Guia SQLite FTS5" in md_files[0].read_text(encoding="utf-8")
    finally:
        ctrl.shutdown()
