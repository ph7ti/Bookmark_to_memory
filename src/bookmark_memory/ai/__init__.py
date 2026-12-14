"""Etapa 4 — Camada de IA: provedores, roteador, síntese, embeddings e benchmark."""

from bookmark_memory.ai.benchmark import (
    CaseEvalResult,
    GoldenCase,
    ModelBenchmarkSummary,
    evaluate_model_on_dataset,
    load_golden_dataset,
    render_benchmark_markdown,
)
from bookmark_memory.ai.embeddings import (
    LOCAL_HASH_EMBEDDING_MODEL,
    compute_local_hash_embedding,
    cosine_similarity,
    hybrid_search_bookmarks,
    index_embeddings,
)
from bookmark_memory.ai.providers import (
    LLMResponse,
    OpenAICompatibleProvider,
    ProviderConfig,
    extract_json_object,
)
from bookmark_memory.ai.router import (
    AIRouter,
    BudgetExceededError,
    BudgetGuard,
    CostSimulation,
    TaskKind,
    simulate_batch_cost,
)
from bookmark_memory.ai.synthesis import (
    SYNTHESIS_PROMPT_VERSION,
    ExcerptCitation,
    RelatedConcept,
    SynthesisOutput,
    SynthesisRunResult,
    synthesize_bookmark,
    verify_citation_grounding,
)

__all__ = [
    "AIRouter",
    "BudgetExceededError",
    "BudgetGuard",
    "CaseEvalResult",
    "CostSimulation",
    "ExcerptCitation",
    "GoldenCase",
    "LLMResponse",
    "LOCAL_HASH_EMBEDDING_MODEL",
    "ModelBenchmarkSummary",
    "OpenAICompatibleProvider",
    "ProviderConfig",
    "RelatedConcept",
    "SYNTHESIS_PROMPT_VERSION",
    "SynthesisOutput",
    "SynthesisRunResult",
    "TaskKind",
    "compute_local_hash_embedding",
    "cosine_similarity",
    "evaluate_model_on_dataset",
    "extract_json_object",
    "hybrid_search_bookmarks",
    "index_embeddings",
    "load_golden_dataset",
    "render_benchmark_markdown",
    "simulate_batch_cost",
    "synthesize_bookmark",
    "verify_citation_grounding",
]
