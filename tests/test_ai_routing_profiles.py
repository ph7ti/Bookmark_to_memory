"""Testes de perfis de IA, roteamento por tarefa e triagem rápida em lote."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from bookmark_memory.ai.catalog_triage import catalog_pending_batch
from bookmark_memory.ai.config import (
    AIProfileConfig,
    ConfiguredAIRouter,
    load_routing_store,
    resolve_profile_for_task,
    set_task_routes,
    upsert_profile,
)
from bookmark_memory.ai.providers import OpenAICompatibleProvider, ProviderConfig
from bookmark_memory.ai.router import AIRouter, TaskKind
from bookmark_memory.api.app import create_app
from bookmark_memory.capture.pipeline import CapturePipeline
from bookmark_memory.catalog.topics import assign_topic, create_or_get_topic
from bookmark_memory.cli import app as cli_app
from bookmark_memory.domain.enums import (
    CaptureMethod,
    CaptureStatus,
    PrivacyClass,
    ProviderTier,
    SynthesisTargetType,
)
from bookmark_memory.storage.cas import ContentAddressedStore
from bookmark_memory.storage.database import Database
from bookmark_memory.storage.repository import FoundationRepository

runner = CliRunner()
TEST_TOKEN = "local-routing-token-secret-1234567890"


def test_ai_profiles_persistence_and_per_task_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_SECRET_AI_KEY", "sk-super-secret-value")

    p_fast = AIProfileConfig(
        id="local-fast",
        provider_name="llama.cpp",
        tier=ProviderTier.LOCAL,
        base_url="http://127.0.0.1:8082/v1",
        model="lfm2-1.2b-extract",
        quantization="Q8_0",
        api_key_env="MY_SECRET_AI_KEY",
        max_chars=2500,
    )
    p_rich = AIProfileConfig(
        id="local-rich",
        provider_name="llama.cpp",
        tier=ProviderTier.LOCAL,
        base_url="http://127.0.0.1:8082/v1",
        model="qwen3-4b-instruct-2507",
        quantization="Q4_K_M",
        api_key_env="MY_SECRET_AI_KEY",
        max_chars=6000,
    )
    upsert_profile(tmp_path, p_fast)
    upsert_profile(tmp_path, p_rich)

    # Perfil inexistente falha explicitamente
    with pytest.raises(KeyError):
        set_task_routes(tmp_path, catalog="nao-existe")

    set_task_routes(tmp_path, catalog="local-fast", synthesis="local-rich", roteiro="local-rich")
    store = load_routing_store(tmp_path)

    assert resolve_profile_for_task(store, TaskKind.CATALOG).model == "lfm2-1.2b-extract"
    assert resolve_profile_for_task(store, TaskKind.SYNTHESIS).model == "qwen3-4b-instruct-2507"
    assert resolve_profile_for_task(store, TaskKind.ROTEIRO).model == "qwen3-4b-instruct-2507"
    assert (
        resolve_profile_for_task(store, TaskKind.SYNTHESIS, override_profile_id="local-fast").id
        == "local-fast"
    )

    # Representação pública nunca vaza o valor da variável de ambiente
    pub = store.profiles["local-fast"].to_public_dict()
    assert "sk-super-secret-value" not in json.dumps(pub)
    assert pub["has_api_key_env"] is True

    with ConfiguredAIRouter(store) as router:
        assert router.get_provider(TaskKind.CATALOG).config.model == "lfm2-1.2b-extract"
        assert router.get_provider(TaskKind.SYNTHESIS).config.model == "qwen3-4b-instruct-2507"
        assert router.get_provider(TaskKind.ROTEIRO).config.model == "qwen3-4b-instruct-2507"


def test_catalog_pending_batch_triages_real_pages_and_discards_login(tmp_path: Path) -> None:
    db = Database(tmp_path / "memory.db")
    db.migrate()
    cas = ContentAddressedStore(tmp_path / "cas")
    repo = FoundationRepository(db, cas)
    repo.register_source_profile(profile_id="chrome", kind="chromium", label="Chrome")

    bm_ok = repo.upsert_bookmark_delta(
        source_profile_id="chrome",
        browser_guid="g-k8s",
        url="https://docs.example.org/k8s-finalizers",
        title="K8s Finalizers",
    )
    bm_login = repo.upsert_bookmark_delta(
        source_profile_id="chrome",
        browser_guid="g-login",
        url="https://portal.example.org/app",
        title="Portal App",
    )
    repo.record_snapshot(
        bookmark_id=bm_ok.bookmark_id,
        raw_content=(
            b"<html><head><title>K8s Finalizers</title></head><body><article>"
            b"<p>Use kubectl patch namespace to clear stuck finalizers.</p>"
            b"</article></body></html>"
        ),
        content_type="text/html",
        final_url="https://docs.example.org/k8s-finalizers",
        capture_method=CaptureMethod.HTTP_GET,
    )
    repo.record_snapshot(
        bookmark_id=bm_login.bookmark_id,
        raw_content=(
            b"<html><head><title>Portal</title></head><body>"
            b"<p>Sign in with your corporate SSO account.</p></body></html>"
        ),
        content_type="text/html",
        final_url="https://portal.example.org/app",
        capture_method=CaptureMethod.HTTP_GET,
    )
    CapturePipeline(repo).extract_pending()

    # Tópico humano pré-existente na taxonomia (nunca sobrescrito por IA)
    create_or_get_topic(repo, name="Kubernetes", curated_by_human=True)
    assign_topic(repo, bookmark_id=bm_ok.bookmark_id, topic_slug="kubernetes", assigned_by="human")

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_msg = body["messages"][1]["content"]
        assert "Tópicos existentes na base: kubernetes" in user_msg
        if "corporate SSO" in user_msg:
            payload = {"is_login_page": True}
        else:
            payload = {
                "is_login_page": False,
                "short_summary": "Explica como remover finalizers presos usando kubectl patch.",
                "topics": ["kubernetes", "troubleshooting"],
                "detected_tech": ["kubernetes", "kubectl"],
                "operational_value": "alto",
            }
        return httpx.Response(
            200,
            json={
                "model": "lfm2-1.2b-extract",
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 60},
            },
        )

    cfg = ProviderConfig(
        name="llama.cpp",
        tier=ProviderTier.LOCAL,
        base_url="http://mock.local/v1",
        model="lfm2-1.2b-extract",
    )
    client = httpx.Client(base_url=cfg.base_url, transport=httpx.MockTransport(handler))
    with OpenAICompatibleProvider(cfg, client=client) as provider:
        router = AIRouter({TaskKind.CATALOG: provider})
        summary = catalog_pending_batch(repo, router, max_items=10)

    assert summary.processed == 2
    assert summary.cataloged == 1
    assert summary.discarded_login == 1
    assert summary.failed == 0

    # Página de login foi reclassificada e descartada
    with repo.db.transaction() as conn:
        row = conn.execute(
            "SELECT capture_status, privacy_class FROM bookmarks WHERE id = ?",
            (bm_login.bookmark_id,),
        ).fetchone()
    assert row["capture_status"] == CaptureStatus.LOGIN.value
    assert row["privacy_class"] == PrivacyClass.AUTENTICADO.value
    assert repo.list_syntheses(SynthesisTargetType.BOOKMARK, bm_ok.bookmark_id)[0]["version"] == 1


def test_api_and_cli_ai_routing_endpoints(tmp_path: Path) -> None:
    res1 = runner.invoke(
        cli_app,
        [
            "ai",
            "add-profile",
            "local-fast",
            "--base-url",
            "http://127.0.0.1:8082/v1",
            "--model",
            "lfm2-1.2b-extract",
            "--max-chars",
            "2500",
            "--data-dir",
            str(tmp_path),
        ],
    )
    assert res1.exit_code == 0

    res2 = runner.invoke(
        cli_app,
        [
            "ai",
            "add-profile",
            "local-rich",
            "--base-url",
            "http://127.0.0.1:8082/v1",
            "--model",
            "qwen3-4b-instruct-2507",
            "--data-dir",
            str(tmp_path),
        ],
    )
    assert res2.exit_code == 0

    res_route = runner.invoke(
        cli_app,
        [
            "ai",
            "set-route",
            "--catalog",
            "local-fast",
            "--synthesis",
            "local-rich",
            "--roteiro",
            "local-rich",
            "--data-dir",
            str(tmp_path),
        ],
    )
    assert res_route.exit_code == 0

    res_list = runner.invoke(cli_app, ["ai", "profiles", "--data-dir", str(tmp_path)])
    assert res_list.exit_code == 0
    assert "local-fast" in res_list.stdout
    assert "local-rich" in res_list.stdout

    api_app = create_app(tmp_path, api_token=TEST_TOKEN)
    client = TestClient(api_app)
    auth = {"Authorization": f"Bearer {TEST_TOKEN}"}

    get_res = client.get("/v1/ai/routing", headers=auth)
    assert get_res.status_code == 200
    assert get_res.json()["routing"] == {
        "catalog": "local-fast",
        "synthesis": "local-rich",
        "roteiro": "local-rich",
    }

    put_res = client.put("/v1/ai/routing", headers=auth, json={"synthesis": "local-fast"})
    assert put_res.status_code == 200
    assert put_res.json()["routing"]["synthesis"] == "local-fast"

    bad_put = client.put("/v1/ai/routing", headers=auth, json={"catalog": "unknown"})
    assert bad_put.status_code == 404
