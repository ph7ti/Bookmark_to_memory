"""Testes da Etapa 4 — Provedores OpenAI, roteador com hard gate, síntese, RRF e benchmark."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from bookmark_memory.ai.benchmark import (
    evaluate_model_on_dataset,
    load_golden_dataset,
    render_benchmark_markdown,
)
from bookmark_memory.ai.embeddings import (
    compute_local_hash_embedding,
    cosine_similarity,
    hybrid_search_bookmarks,
    index_embeddings,
)
from bookmark_memory.ai.providers import (
    OpenAICompatibleProvider,
    ProviderConfig,
    extract_json_object,
)
from bookmark_memory.ai.router import (
    AIRouter,
    BudgetExceededError,
    BudgetGuard,
    TaskKind,
    simulate_batch_cost,
)
from bookmark_memory.ai.synthesis import (
    ExcerptCitation,
    LoginPageDiscardedError,
    synthesize_bookmark,
    verify_citation_grounding,
)
from bookmark_memory.capture.pipeline import CapturePipeline
from bookmark_memory.catalog.search import SearchFilters
from bookmark_memory.domain.enums import (
    CaptureMethod,
    CaptureStatus,
    PrivacyClass,
    ProviderTier,
    SynthesisTargetType,
)
from bookmark_memory.domain.privacy import PrivacyOverride, PrivacyPolicyViolation
from bookmark_memory.storage.cas import ContentAddressedStore
from bookmark_memory.storage.database import Database
from bookmark_memory.storage.repository import FoundationRepository

SAMPLE_HTML = (
    b"<html><head><title>PostgreSQL pg_repack Guide</title></head>"
    b"<body><article><p>VACUUM FULL takes an ACCESS EXCLUSIVE lock in PostgreSQL. "
    b"Use pg_repack instead to compact bloated tables online while keeping reads "
    b"and writes available. Ensure 2x free disk space before starting.</p>"
    b"</article></body></html>"
)


def _make_mock_provider(
    response_payload: dict[str, object],
    *,
    tier: ProviderTier = ProviderTier.LOCAL,
    model: str = "mock-lfm2.5",
    cost_in: float = 0.0,
    cost_out: float = 0.0,
) -> OpenAICompatibleProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": model,
                "choices": [{"message": {"content": json.dumps(response_payload)}}],
                "usage": {"prompt_tokens": 200, "completion_tokens": 120},
            },
        )

    cfg = ProviderConfig(
        name="mock-server",
        tier=tier,
        base_url="http://mock.local/v1",
        model=model,
        quantization="Q8_0",
        cost_per_1m_input_usd=cost_in,
        cost_per_1m_output_usd=cost_out,
    )
    client = httpx.Client(base_url=cfg.base_url, transport=httpx.MockTransport(handler))
    return OpenAICompatibleProvider(cfg, client=client)


def test_extract_json_object_strips_think_and_code_fences() -> None:
    raw = '<think>analisando...</think>\n```json\n{"summary": "ok", "topics": ["pg"]}\n```'
    cleaned, parsed = extract_json_object(raw)
    assert "<think>" not in cleaned
    assert parsed == {"summary": "ok", "topics": ["pg"]}


def test_provider_falls_back_to_reasoning_content_when_content_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "thinking-local",
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "reasoning_content": (
                                'pensando... {"is_login_page": true, "summary": "Login page"}'
                            ),
                        }
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 30},
            },
        )

    cfg = ProviderConfig(
        name="llama.cpp",
        tier=ProviderTier.LOCAL,
        base_url="http://mock.local/v1",
        model="thinking-local",
    )
    client = httpx.Client(base_url=cfg.base_url, transport=httpx.MockTransport(handler))
    with OpenAICompatibleProvider(cfg, client=client) as provider:
        resp = provider.chat_json(system_prompt="s", user_prompt="u")
    assert resp.parsed_json == {"is_login_page": True, "summary": "Login page"}


def test_router_enforces_privacy_hard_gate_and_budget_cap() -> None:
    payload = {"summary": "Resumo válido de teste técnico."}
    remote_provider = _make_mock_provider(
        payload,
        tier=ProviderTier.REMOTO_PUBLICO,
        model="remote-public-llm",
        cost_in=10.0,
        cost_out=30.0,
    )
    router = AIRouter(
        {TaskKind.SYNTHESIS: remote_provider},
        budget_guard=BudgetGuard(limit_usd=0.05),
    )

    # Item interno em provedor remoto público é bloqueado ANTES de chamar a rede
    with pytest.raises(PrivacyPolicyViolation):
        router.invoke_json(
            task=TaskKind.SYNTHESIS,
            privacy_classes=[PrivacyClass.INTERNO],
            system_prompt="sys",
            user_prompt="usr",
            source_hashes=["a" * 64],
            prompt_version="p-v1",
        )

    # Com PrivacyOverride explícito, passa e registra o override na proveniência
    override = PrivacyOverride(
        approved_by_user=True,
        reason="Trecho sanitizado manualmente para teste",
        operation_id="op-sync-1",
    )
    _, prov = router.invoke_json(
        task=TaskKind.SYNTHESIS,
        privacy_classes=[PrivacyClass.INTERNO],
        system_prompt="sys",
        user_prompt="usr",
        source_hashes=["a" * 64],
        prompt_version="p-v1",
        privacy_override=override,
    )
    assert prov.privacy_override == override

    # Simulação de lote e teto de orçamento
    sim = simulate_batch_cost([4000, 4000, 4000], remote_provider.config, budget_limit_usd=0.01)
    assert sim.within_budget is False

    tight_router = AIRouter(
        {TaskKind.SYNTHESIS: remote_provider},
        budget_guard=BudgetGuard(limit_usd=0.0001),
    )
    with pytest.raises(BudgetExceededError):
        tight_router.invoke_json(
            task=TaskKind.SYNTHESIS,
            privacy_classes=[PrivacyClass.PUBLICO],
            system_prompt="sys",
            user_prompt="usr",
            source_hashes=["a" * 64],
            prompt_version="p-v1",
        )


def test_versioned_synthesis_with_grounded_citations_and_hybrid_search(tmp_path: Path) -> None:
    db = Database(tmp_path / "memory.db")
    db.migrate()
    cas = ContentAddressedStore(tmp_path / "cas")
    repo = FoundationRepository(db, cas)
    repo.register_source_profile(profile_id="chrome", kind="chromium", label="Chrome")

    bm = repo.upsert_bookmark_delta(
        source_profile_id="chrome",
        browser_guid="g-pg",
        url="https://docs.example.org/pg-repack",
        title="PG Repack",
    )
    repo.record_snapshot(
        bookmark_id=bm.bookmark_id,
        raw_content=SAMPLE_HTML,
        content_type="text/html",
        final_url="https://docs.example.org/pg-repack",
        capture_method=CaptureMethod.HTTP_GET,
    )
    CapturePipeline(repo).extract_pending()

    # Verifica citação fundamentada vs inventada
    checks = verify_citation_grounding(
        [
            ExcerptCitation(
                quote="Use pg_repack instead to compact bloated tables", claim="sem lock"
            ),
            ExcerptCitation(quote="frase totalmente inventada pelo modelo", claim="falsa"),
        ],
        (
            "VACUUM FULL takes an ACCESS EXCLUSIVE lock. "
            "Use pg_repack instead to compact bloated tables."
        ),
    )
    assert checks[0]["grounded"] is True
    assert checks[1]["grounded"] is False

    # Executa duas versões com modelos diferentes e confirma que ambas são preservadas
    p1 = _make_mock_provider(
        {
            "summary": "Usa pg_repack no PostgreSQL para evitar lock exclusivo do VACUUM FULL.",
            "key_points": ["Exige 2x espaço livre em disco."],
            "topics": ["postgresql", "manutencao"],
            "detected_tech": ["postgresql", "pg_repack"],
            "citations": [
                {
                    "quote": "Use pg_repack instead to compact bloated tables online",
                    "claim": "Permite compactar sem derrubar leituras/escritas",
                }
            ],
            "relations": [{"concept": "VACUUM FULL", "relation": "substitui"}],
        },
        model="lfm2.5-2.6b",
    )
    p2 = _make_mock_provider(
        {
            "summary": "Guia prático de pg_repack para manutenção online de bloat em PostgreSQL.",
            "key_points": ["Evita ACCESS EXCLUSIVE lock."],
            "topics": ["postgresql"],
            "detected_tech": ["postgresql", "pg_repack"],
            "citations": [
                {
                    "quote": "VACUUM FULL takes an ACCESS EXCLUSIVE lock in PostgreSQL",
                    "claim": "Motivo para evitar VACUUM FULL",
                }
            ],
            "relations": [],
        },
        model="qwen3-4b",
    )

    r1 = synthesize_bookmark(repo, AIRouter({TaskKind.SYNTHESIS: p1}), bm.bookmark_id)
    r2 = synthesize_bookmark(repo, AIRouter({TaskKind.SYNTHESIS: p2}), bm.bookmark_id)

    assert (r1.version, r2.version) == (1, 2)
    assert r1.grounded_citations == 1
    assert r2.grounded_citations == 1

    history = repo.list_syntheses(SynthesisTargetType.BOOKMARK, bm.bookmark_id)
    assert [h["model"] for h in history] == ["lfm2.5-2.6b", "qwen3-4b"]

    # Embeddings locais + busca híbrida RRF
    assert index_embeddings(repo) == 1
    v_a = compute_local_hash_embedding("postgresql pg_repack compactacao")
    v_b = compute_local_hash_embedding("postgresql pg_repack bloat")
    assert cosine_similarity(v_a, v_b) > 0.3

    hits = hybrid_search_bookmarks(repo, SearchFilters(query="pg_repack"))
    assert len(hits) == 1
    assert hits[0].bookmark_id == bm.bookmark_id


def test_benchmark_harness_evaluates_golden_dataset() -> None:
    dataset_path = Path(__file__).resolve().parents[1] / "benchmarks" / "golden_catalog_v1.json"
    dataset = load_golden_dataset(dataset_path)
    assert len(dataset) == 6

    # Mock respondendo corretamente apenas no primeiro caso para verificar cálculo de métricas
    first = dataset[0]
    provider = _make_mock_provider(
        {
            "summary": "Use pg_repack em vez de VACUUM FULL exigindo 2x de espaço livre.",
            "key_points": ["pg_repack evita lock exclusivo"],
            "topics": ["postgresql"],
            "detected_tech": ["postgresql", "pg_repack"],
            "citations": [
                {
                    "quote": "VACUUM FULL rewrites an entire PostgreSQL table",
                    "claim": "Explica o lock do VACUUM FULL",
                }
            ],
            "relations": [],
        },
        model="mock-bench",
    )
    summary = evaluate_model_on_dataset(provider.config, [first], provider=provider)
    assert summary.valid_json_rate == 1.0
    assert summary.extraction_fidelity == 1.0
    assert summary.classification_score == 1.0
    assert summary.invention_rate == 0.0
    assert summary.qualified_for_catalog is True
    assert summary.qualified_for_synthesis is True

    md = render_benchmark_markdown([summary])
    assert "mock-bench" in md
    assert "| SIM | SIM |" in md


def test_synthesis_discards_login_page_detected_by_model(tmp_path: Path) -> None:
    db = Database(tmp_path / "memory.db")
    db.migrate()
    cas = ContentAddressedStore(tmp_path / "cas")
    repo = FoundationRepository(db, cas)
    repo.register_source_profile(profile_id="chrome", kind="chromium", label="Chrome")

    bm = repo.upsert_bookmark_delta(
        source_profile_id="chrome",
        browser_guid="g-sso",
        url="https://portal.example.org/workspace",
        title="Portal Workspace",
    )
    repo.record_snapshot(
        bookmark_id=bm.bookmark_id,
        raw_content=(
            b"<html><body><p>Sign in with your corporate SSO account to continue.</p></body></html>"
        ),
        content_type="text/html",
        final_url="https://portal.example.org/workspace",
        capture_method=CaptureMethod.HTTP_GET,
    )
    CapturePipeline(repo).extract_pending()

    login_provider = _make_mock_provider(
        {
            "is_login_page": True,
            "summary": "Tela de autenticação corporativa SSO sem conteúdo técnico.",
            "key_points": [],
            "topics": [],
            "detected_tech": [],
            "citations": [],
            "relations": [],
        },
        model="mock-login-detector",
    )
    with pytest.raises(LoginPageDiscardedError):
        synthesize_bookmark(repo, AIRouter({TaskKind.SYNTHESIS: login_provider}), bm.bookmark_id)

    with repo.db.transaction() as conn:
        row = conn.execute(
            "SELECT capture_status, privacy_class FROM bookmarks WHERE id = ?",
            (bm.bookmark_id,),
        ).fetchone()
    assert row["capture_status"] == CaptureStatus.LOGIN.value
    assert row["privacy_class"] == PrivacyClass.AUTENTICADO.value
    assert repo.list_syntheses(SynthesisTargetType.BOOKMARK, bm.bookmark_id) == []


def test_synthesis_output_rejects_prompt_placeholders() -> None:
    from pydantic import ValidationError

    from bookmark_memory.ai.synthesis import SynthesisOutput

    with pytest.raises(ValidationError, match="placeholder"):
        SynthesisOutput.model_validate(
            {
                "is_login_page": False,
                "summary": "Resumo objetivo em português (2 a 4 frases) fiel ao texto.",
                "key_points": ["Ponto prático 1"],
            }
        )
