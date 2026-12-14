"""Benchmark empírico de qualificação de modelos locais com gabarito (PROJECT.md §12, §18).

Mede as 4 métricas exigidas pela diretriz antes de fixar o catálogo como tarefa local:
1. Taxa de saída estruturada válida (`valid_json_rate`)
2. Fidelidade de extração (`extraction_fidelity`: citações verificadas + fatos obrigatórios)
3. Acerto de classificação (`classification_f1`: precisão/revocação em tecnologias e tópicos)
4. Taxa de invenção (`invention_rate`: citações não localizadas + tecnologias inventadas)
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from bookmark_memory.ai.providers import OpenAICompatibleProvider, ProviderConfig
from bookmark_memory.ai.synthesis import (
    SYNTHESIS_SYSTEM_PROMPT,
    SynthesisOutput,
    build_synthesis_user_prompt,
    verify_citation_grounding,
)
from bookmark_memory.catalog.topics import slugify


class GoldenCase(BaseModel):
    """Um caso do conjunto de referência com gabarito verificado."""

    id: str
    title: str
    url: str
    text: str
    expected_tech: list[str] = Field(default_factory=list)
    forbidden_tech: list[str] = Field(default_factory=list)
    acceptable_topics: list[str] = Field(default_factory=list)
    required_facts: list[str] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class CaseEvalResult:
    case_id: str
    valid_json: bool
    latency_ms: float
    fact_recall: float
    citation_grounding: float
    tech_f1: float
    topic_hit: bool
    invention_score: float
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ModelBenchmarkSummary:
    model_id: str
    model_label: str
    quantization: str | None
    total_cases: int
    valid_json_rate: float
    extraction_fidelity: float
    classification_score: float
    invention_rate: float
    avg_latency_ms: float
    qualified_for_catalog: bool
    qualified_for_synthesis: bool
    cases: list[CaseEvalResult]


def load_golden_dataset(path: Path) -> list[GoldenCase]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [GoldenCase.model_validate(item) for item in raw]


def _f1_score(predicted: set[str], expected: set[str]) -> float:
    if not expected and not predicted:
        return 1.0
    if not expected or not predicted:
        return 0.0
    tp = len(predicted & expected)
    if tp == 0:
        return 0.0
    precision = tp / len(predicted)
    recall = tp / len(expected)
    return 2.0 * precision * recall / (precision + recall)


def evaluate_model_on_dataset(
    config: ProviderConfig,
    dataset: list[GoldenCase],
    *,
    model_label: str | None = None,
    provider: OpenAICompatibleProvider | None = None,
) -> ModelBenchmarkSummary:
    """Executa um modelo no conjunto de referência e calcula todas as métricas de qualificação."""
    owns_provider = provider is None
    client_provider = provider or OpenAICompatibleProvider(config)
    results: list[CaseEvalResult] = []

    try:
        for case in dataset:
            user_prompt = build_synthesis_user_prompt(
                title=case.title,
                url=case.url,
                clean_text=case.text,
            )
            try:
                resp = client_provider.chat_json(
                    system_prompt=SYNTHESIS_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    temperature=0.0,
                    max_tokens=900,
                )
            except Exception as exc:
                results.append(
                    CaseEvalResult(
                        case_id=case.id,
                        valid_json=False,
                        latency_ms=0.0,
                        fact_recall=0.0,
                        citation_grounding=0.0,
                        tech_f1=0.0,
                        topic_hit=False,
                        invention_score=1.0,
                        error=str(exc),
                    )
                )
                continue

            if resp.parsed_json is None:
                results.append(
                    CaseEvalResult(
                        case_id=case.id,
                        valid_json=False,
                        latency_ms=resp.latency_ms,
                        fact_recall=0.0,
                        citation_grounding=0.0,
                        tech_f1=0.0,
                        topic_hit=False,
                        invention_score=1.0,
                        error="Resposta não é JSON válido.",
                    )
                )
                continue

            try:
                output = SynthesisOutput.model_validate(resp.parsed_json)
            except ValidationError as exc:
                results.append(
                    CaseEvalResult(
                        case_id=case.id,
                        valid_json=False,
                        latency_ms=resp.latency_ms,
                        fact_recall=0.0,
                        citation_grounding=0.0,
                        tech_f1=0.0,
                        topic_hit=False,
                        invention_score=1.0,
                        error=f"Schema inválido: {exc.error_count()} erro(s).",
                    )
                )
                continue

            # 1. Fatos obrigatórios no resumo + pontos-chave
            combined_out = (output.summary + " " + " ".join(output.key_points)).lower()
            if case.required_facts:
                hits = sum(1 for fact in case.required_facts if fact.lower() in combined_out)
                fact_recall = hits / len(case.required_facts)
            else:
                fact_recall = 1.0

            # 2. Citações verificadas literalmente na fonte
            verified = verify_citation_grounding(output.citations, case.text)
            if verified:
                citation_grounding = sum(1 for c in verified if c["grounded"]) / len(verified)
                ungrounded_ratio = 1.0 - citation_grounding
            else:
                citation_grounding = 0.0
                ungrounded_ratio = 0.5

            # 3. Classificação de tecnologias e tópicos
            pred_tech = {t.strip().lower() for t in output.detected_tech if t.strip()}
            exp_tech = {t.strip().lower() for t in case.expected_tech}
            forbidden_tech = {t.strip().lower() for t in case.forbidden_tech}
            tech_f1 = _f1_score(pred_tech, exp_tech)

            pred_topics: set[str] = set()
            for t in output.topics:
                try:
                    pred_topics.add(slugify(t))
                except ValueError:
                    continue
            acceptable = {slugify(t) for t in case.acceptable_topics}
            topic_hit = bool(pred_topics & acceptable) if acceptable else True

            # 4. Invenção: tecnologias proibidas ou ausentes do texto + citações inventadas
            source_lower = case.text.lower() + " " + case.title.lower()
            hallucinated_tech = [
                t
                for t in pred_tech
                if t in forbidden_tech or (t not in exp_tech and t not in source_lower)
            ]
            tech_invention = len(hallucinated_tech) / max(1, len(pred_tech)) if pred_tech else 0.0
            invention_score = min(1.0, 0.5 * ungrounded_ratio + 0.5 * tech_invention)

            results.append(
                CaseEvalResult(
                    case_id=case.id,
                    valid_json=True,
                    latency_ms=resp.latency_ms,
                    fact_recall=fact_recall,
                    citation_grounding=citation_grounding,
                    tech_f1=tech_f1,
                    topic_hit=topic_hit,
                    invention_score=invention_score,
                )
            )
    finally:
        if owns_provider:
            client_provider.close()

    total = len(results) or 1
    valid_json_rate = sum(1 for r in results if r.valid_json) / total
    extraction_fidelity = (
        sum(0.5 * r.fact_recall + 0.5 * r.citation_grounding for r in results) / total
    )
    classification_score = (
        sum(0.7 * r.tech_f1 + 0.3 * (1.0 if r.topic_hit else 0.0) for r in results) / total
    )
    invention_rate = sum(r.invention_score for r in results) / total
    avg_latency_ms = sum(r.latency_ms for r in results) / total

    # Critérios explícitos de qualificação por tarefa (PROJECT.md §12)
    qualified_for_catalog = (
        valid_json_rate >= 0.80 and classification_score >= 0.70 and invention_rate <= 0.25
    )
    qualified_for_synthesis = (
        qualified_for_catalog and extraction_fidelity >= 0.75 and invention_rate <= 0.15
    )

    return ModelBenchmarkSummary(
        model_id=config.model,
        model_label=model_label or config.model,
        quantization=config.quantization,
        total_cases=len(results),
        valid_json_rate=round(valid_json_rate, 3),
        extraction_fidelity=round(extraction_fidelity, 3),
        classification_score=round(classification_score, 3),
        invention_rate=round(invention_rate, 3),
        avg_latency_ms=round(avg_latency_ms, 1),
        qualified_for_catalog=qualified_for_catalog,
        qualified_for_synthesis=qualified_for_synthesis,
        cases=results,
    )


def render_benchmark_markdown(
    summaries: list[ModelBenchmarkSummary],
    *,
    dataset_name: str = "golden_catalog_v1",
) -> str:
    lines = [
        f"# Benchmark de Qualificação de Modelos Locais (`{dataset_name}`)",
        "",
        "Critérios de qualificação (`PROJECT.md §12` / `§18`):",
        "- **Catalogação local:** JSON válido ≥ 80%, classificação ≥ 70%, invenção ≤ 25%.",
        "- **Síntese local:** critérios de catalogação + fidelidade ≥ 75% e invenção ≤ 15%.",
        "",
        (
            "| Modelo | Quant. | JSON | Fidelidade | Classif. "
            "| Invenção | Latência | Catálogo | Síntese |"
        ),
        "|---|---|---:|---:|---:|---:|---:|:---:|:---:|",
    ]
    for s in summaries:
        lines.append(
            f"| {s.model_label} | `{s.quantization or '-'}` | "
            f"{s.valid_json_rate * 100:.0f}% | "
            f"{s.extraction_fidelity * 100:.0f}% | "
            f"{s.classification_score * 100:.0f}% | "
            f"{s.invention_rate * 100:.0f}% | "
            f"{s.avg_latency_ms:.0f} ms | "
            f"{'SIM' if s.qualified_for_catalog else 'NÃO'} | "
            f"{'SIM' if s.qualified_for_synthesis else 'NÃO'} |"
        )
    lines.append("")
    return "\n".join(lines)


def serialize_benchmark_json(summaries: list[ModelBenchmarkSummary]) -> str:
    return json.dumps([asdict(s) for s in summaries], indent=2, ensure_ascii=False) + "\n"
