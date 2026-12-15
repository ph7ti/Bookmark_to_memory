"""Síntese versionada com citação por trecho verificável e proveniência (PROJECT.md §8, §9, §13)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from bookmark_memory.ai.router import AIRouter, TaskKind
from bookmark_memory.catalog.topics import assign_topic, create_or_get_topic, slugify
from bookmark_memory.domain.contracts import Provenance
from bookmark_memory.domain.enums import CaptureStatus, PrivacyClass, SynthesisTargetType
from bookmark_memory.domain.privacy import PrivacyOverride
from bookmark_memory.storage.repository import FoundationRepository

SYNTHESIS_PROMPT_VERSION = "synthesis-v1.2"

SYNTHESIS_SYSTEM_PROMPT = """Você é um analista técnico para uma memória operacional pessoal.
Analise APENAS o texto fornecido da fonte capturada. Extraia conhecimento operacional real:
comandos, parâmetros, pré-requisitos, riscos e procedimentos explicitamente presentes no texto.
NUNCA invente informações e NUNCA devolva textos genéricos ou exemplos do esquema.

Responda EXCLUSIVAMENTE com um objeto JSON válido contendo exatamente estas chaves:
- "is_login_page": booleano (true se a página for tela de login, autenticação, SSO ou acesso
  restrito sem conteúdo técnico real; caso contrário false).
- "summary": string em português (2 a 4 frases objetivas resumindo o conteúdo técnico real).
- "key_points": lista de strings com comandos, flags, conceitos ou passos práticos do texto.
- "topics": lista de 1 a 4 slugs curtos em minúsculas (ex.: "kubernetes", "proxmox").
- "detected_tech": lista de tecnologias/ferramentas explicitamente mencionadas no texto.
- "citations": lista de objetos {"quote": string, "claim": string}, onde "quote" é trecho curto
  copiado LITERALMENTE no idioma original da fonte (5 a 25 palavras) e "claim" explica o apoio.
- "relations": lista de objetos {"concept": string, "relation": string}.

Não inclua texto fora do objeto JSON."""

_WS_RE = re.compile(r"\s+")

_PLACEHOLDER_PATTERNS = (
    "resumo objetivo em português",
    "ponto prático 1",
    "ponto prático 2",
    "trecho curto copiado literalmente da fonte",
    "o que este trecho sustenta",
    "slug-topico-1",
)


class ExcerptCitation(BaseModel):
    """Citação verificável vinculada a um trecho literal do snapshot extraído."""

    quote: str = Field(..., min_length=3)
    claim: str = Field(..., min_length=3)


class RelatedConcept(BaseModel):
    """Relação semântica extraída entre conceitos da fonte."""

    concept: str = Field(..., min_length=1)
    relation: str = Field(..., min_length=1)


class LoginPageDiscardedError(ValueError):
    """Disparado quando o modelo identifica que o conteúdo capturado é uma página de login."""


class SynthesisOutput(BaseModel):
    """Contrato estruturado esperado da camada de IA na síntese/catalogação."""

    is_login_page: bool = False
    summary: str = Field(..., min_length=10)
    key_points: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    detected_tech: list[str] = Field(default_factory=list)
    citations: list[ExcerptCitation] = Field(default_factory=list)
    relations: list[RelatedConcept] = Field(default_factory=list)

    @field_validator("summary")
    @classmethod
    def _reject_prompt_placeholder_summary(cls, value: str) -> str:
        lowered = value.strip().lower()
        if any(pat in lowered for pat in _PLACEHOLDER_PATTERNS):
            raise ValueError("Modelo ecoou placeholder do prompt em vez de sintetizar a fonte.")
        return value.strip()

    @field_validator("key_points", mode="before")
    @classmethod
    def _coerce_key_points(cls, value: Any) -> Any:
        """Normaliza `key_points` quando modelos compactos retornam dicts em vez de strings."""
        if not isinstance(value, list):
            return []
        normalized: list[str] = []
        for item in value:
            if isinstance(item, str) and item.strip():
                normalized.append(item.strip())
            elif isinstance(item, dict):
                text = " — ".join(str(v).strip() for v in item.values() if str(v).strip())
                if text:
                    normalized.append(text)
        return normalized

    @field_validator("citations", mode="before")
    @classmethod
    def _coerce_string_citations(cls, value: Any) -> Any:
        """Normaliza citações em string simples de modelos compactos para ExcerptCitation."""
        if not isinstance(value, list):
            return []
        normalized: list[Any] = []
        for item in value:
            if isinstance(item, str) and len(item.strip()) >= 3:
                normalized.append({"quote": item.strip(), "claim": "trecho citado da fonte"})
            elif isinstance(item, dict):
                normalized.append(item)
        return normalized

    @field_validator("relations", mode="before")
    @classmethod
    def _coerce_string_relations(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return []
        normalized: list[Any] = []
        for item in value:
            if isinstance(item, str) and item.strip():
                normalized.append({"concept": item.strip(), "relation": "relacionado"})
            elif isinstance(item, dict):
                normalized.append(item)
        return normalized


@dataclass(frozen=True, slots=True)
class SynthesisRunResult:
    synthesis_id: str
    version: int
    bookmark_id: str
    provenance: Provenance
    output: SynthesisOutput
    grounded_citations: int
    total_citations: int
    topics_assigned: list[str]
    latency_ms: float
    estimated_cost_usd: float


def _normalize_for_quote_check(text: str) -> str:
    return _WS_RE.sub(" ", text.lower()).strip()


def verify_citation_grounding(
    citations: list[ExcerptCitation],
    source_text: str,
) -> list[dict[str, object]]:
    """Verifica quais citações aparecem literalmente no texto extraído do snapshot."""
    norm_source = _normalize_for_quote_check(source_text)
    verified: list[dict[str, object]] = []
    for cit in citations:
        norm_quote = _normalize_for_quote_check(cit.quote)
        grounded = bool(norm_quote and len(norm_quote) >= 6 and norm_quote in norm_source)
        verified.append(
            {
                "quote": cit.quote,
                "claim": cit.claim,
                "grounded": grounded,
            }
        )
    return verified


def build_synthesis_user_prompt(
    *,
    title: str,
    url: str,
    clean_text: str,
    max_chars: int = 12000,
) -> str:
    excerpt = clean_text[:max_chars]
    return (
        f"Título: {title}\n"
        f"URL: {url}\n\n"
        f"--- CONTEÚDO EXTRAÍDO DO SNAPSHOT ---\n"
        f"{excerpt}\n"
        f"--- FIM DO CONTEÚDO ---"
    )


def render_synthesis_markdown(
    output: SynthesisOutput,
    verified_citations: list[dict[str, object]],
    *,
    snapshot_sha256: str,
) -> str:
    lines: list[str] = [
        "## Síntese (derivada por IA — não substitui o snapshot)",
        "",
        output.summary,
        "",
    ]
    if output.key_points:
        lines.append("### Pontos-chave")
        lines.append("")
        for pt in output.key_points:
            lines.append(f"- {pt}")
        lines.append("")

    if verified_citations:
        lines.append(f"### Citações (snapshot `{snapshot_sha256[:12]}`)")
        lines.append("")
        for vc in verified_citations:
            badge = "verificada" if vc["grounded"] else "não localizada literalmente"
            lines.append(f'- "{vc["quote"]}" — {vc["claim"]} _({badge})_')
        lines.append("")

    if output.relations:
        lines.append("### Relações")
        lines.append("")
        for rel in output.relations:
            lines.append(f"- **{rel.concept}** (`{rel.relation}`)")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def synthesize_bookmark(
    repo: FoundationRepository,
    router: AIRouter,
    bookmark_id: str,
    *,
    task: TaskKind = TaskKind.SYNTHESIS,
    temperature: float = 0.1,
    max_chars: int = 8000,
    apply_topics: bool = True,
    privacy_override: PrivacyOverride | None = None,
) -> SynthesisRunResult:
    """Produz nova versão imutável de síntese para um favorito a partir da extração do snapshot."""
    with repo.db.transaction() as conn:
        row = conn.execute(
            """
            SELECT
                b.id AS bookmark_id,
                b.normalized_url,
                b.privacy_class,
                s.content_sha256,
                e.title,
                e.clean_text
            FROM bookmarks b
            JOIN snapshots s ON s.bookmark_id = b.id
            JOIN extractions e ON e.snapshot_id = s.id
            WHERE b.id = ?
            ORDER BY s.captured_at DESC, e.created_at DESC
            LIMIT 1
            """,
            (bookmark_id,),
        ).fetchone()

    if row is None:
        raise KeyError(f"Favorito {bookmark_id!r} não encontrado ou ainda sem snapshot/extração.")

    privacy_class = PrivacyClass(row["privacy_class"])
    snapshot_sha = str(row["content_sha256"])
    clean_text = str(row["clean_text"])
    title = str(row["title"] or row["normalized_url"])
    url = str(row["normalized_url"])

    user_prompt = build_synthesis_user_prompt(
        title=title,
        url=url,
        clean_text=clean_text,
        max_chars=max_chars,
    )
    llm_resp, provenance = router.invoke_json(
        task=task,
        privacy_classes=[privacy_class],
        system_prompt=SYNTHESIS_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        source_hashes=[snapshot_sha],
        prompt_version=SYNTHESIS_PROMPT_VERSION,
        temperature=temperature,
        privacy_override=privacy_override,
    )

    if llm_resp.parsed_json is None:
        raise ValueError(
            f"Modelo {provenance.model!r} não retornou JSON válido: {llm_resp.cleaned_text[:200]!r}"
        )

    # Descarte antecipado de login (mesmo se o modelo omitir `summary`)
    if llm_resp.parsed_json.get("is_login_page") is True:
        with repo.db.transaction() as conn:
            conn.execute(
                """
                UPDATE bookmarks
                SET capture_status = ?, privacy_class = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    CaptureStatus.LOGIN.value,
                    PrivacyClass.AUTENTICADO.value,
                    datetime.now(UTC).isoformat(),
                    bookmark_id,
                ),
            )
        raise LoginPageDiscardedError(
            f"Favorito {bookmark_id!r} identificado como página de login pelo modelo e descartado."
        )

    output = SynthesisOutput.model_validate(llm_resp.parsed_json)

    verified_citations = verify_citation_grounding(output.citations, clean_text)
    grounded_count = sum(1 for c in verified_citations if c["grounded"])
    summary_md = render_synthesis_markdown(
        output,
        verified_citations,
        snapshot_sha256=snapshot_sha,
    )

    synth_id, version = repo.record_synthesis_version(
        target_type=SynthesisTargetType.BOOKMARK,
        target_id=bookmark_id,
        summary_md=summary_md,
        provenance=provenance,
        relations=[r.model_dump() for r in output.relations],
        citations=verified_citations,
    )

    assigned: list[str] = []
    if apply_topics:
        for raw_topic in output.topics[:4]:
            try:
                t_slug = slugify(raw_topic)
            except ValueError:
                continue
            create_or_get_topic(repo, name=raw_topic, curated_by_human=False, slug=t_slug)
            if assign_topic(
                repo,
                bookmark_id=bookmark_id,
                topic_slug=t_slug,
                assigned_by="ai",
                confidence=0.75,
                provenance=provenance,
            ):
                assigned.append(t_slug)

    return SynthesisRunResult(
        synthesis_id=synth_id,
        version=version,
        bookmark_id=bookmark_id,
        provenance=provenance,
        output=output,
        grounded_citations=grounded_count,
        total_citations=len(verified_citations),
        topics_assigned=assigned,
        latency_ms=llm_resp.latency_ms,
        estimated_cost_usd=llm_resp.estimated_cost_usd,
    )
