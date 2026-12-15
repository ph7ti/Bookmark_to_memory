"""Estágio rápido de catálogo e triagem (`TaskKind.CATALOG`, `catalog-v1.0`).

Projetado para rodar em lote com um modelo local leve (ex.: LFM2 1.2B Extract ou LFM3-Omni-2B):
- Descarta páginas de login disfarçadas (`is_login_page: true`).
- Classifica tópicos preferencialmente usando a taxonomia já existente na base.
- Produz resumo curto pesquisável e sinaliza valor operacional (`alto`, `medio`, `baixo`)
  para priorizar quais favoritos merecem síntese rica / geração de roteiros.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from bookmark_memory.ai.router import AIRouter, TaskKind
from bookmark_memory.ai.synthesis import _PLACEHOLDER_PATTERNS, LoginPageDiscardedError
from bookmark_memory.catalog.topics import assign_topic, create_or_get_topic, list_topics, slugify
from bookmark_memory.domain.contracts import Provenance
from bookmark_memory.domain.enums import (
    CaptureStatus,
    JobStatus,
    PrivacyClass,
    SynthesisTargetType,
)
from bookmark_memory.domain.privacy import PrivacyOverride
from bookmark_memory.storage.repository import FoundationRepository

CATALOG_PROMPT_VERSION = "catalog-v1.0"

CATALOG_SYSTEM_PROMPT = """Você faz triagem e catalogação rápida para memória operacional pessoal.
Analise APENAS o texto da fonte fornecida e responda EXCLUSIVAMENTE com um objeto JSON válido:
- "is_login_page": booleano (true se for tela de login, autenticação, SSO ou acesso restrito sem
  conteúdo técnico real; caso contrário false).
- "short_summary": string em português (1 a 2 frases curtas descrevendo o assunto real da página).
- "topics": lista de 1 a 3 slugs curtos em minúsculas (use preferencialmente tópicos da lista
  existente fornecida quando aplicável).
- "detected_tech": lista de tecnologias explicitamente citadas no texto.
- "operational_value": "alto" (procedimento/comandos/diagnóstico prático), "medio" (referência
  conceitual útil) ou "baixo" (superficial/notícia/irrelevante).

Não inclua texto fora do JSON."""


class CatalogOutput(BaseModel):
    """Saída estruturada enxuta da triagem rápida (`TaskKind.CATALOG`)."""

    is_login_page: bool = False
    short_summary: str = Field(..., min_length=10)
    topics: list[str] = Field(default_factory=list)
    detected_tech: list[str] = Field(default_factory=list)
    operational_value: Literal["alto", "medio", "baixo"] = "medio"

    @field_validator("short_summary")
    @classmethod
    def _reject_placeholders(cls, value: str) -> str:
        lowered = value.strip().lower()
        if any(pat in lowered for pat in _PLACEHOLDER_PATTERNS):
            raise ValueError("Modelo ecoou placeholder do prompt na catalogação.")
        return value.strip()


@dataclass(frozen=True, slots=True)
class CatalogItemResult:
    bookmark_id: str
    synthesis_id: str
    version: int
    operational_value: str
    topics_assigned: list[str]
    provenance: Provenance
    latency_ms: float


@dataclass(frozen=True, slots=True)
class CatalogBatchSummary:
    job_id: str
    processed: int
    cataloged: int
    discarded_login: int
    failed: int


def catalog_bookmark(
    repo: FoundationRepository,
    router: AIRouter,
    bookmark_id: str,
    *,
    max_chars: int = 2500,
    existing_topics: list[str] | None = None,
    privacy_override: PrivacyOverride | None = None,
) -> CatalogItemResult:
    """Executa triagem rápida (`TaskKind.CATALOG`) em um favorito capturado e extraído."""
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

    taxonomy = (
        existing_topics if existing_topics is not None else [t.slug for t in list_topics(repo)[:40]]
    )
    taxonomy_line = ", ".join(taxonomy) if taxonomy else "(nenhum ainda)"

    privacy_class = PrivacyClass(row["privacy_class"])
    snapshot_sha = str(row["content_sha256"])
    title = str(row["title"] or row["normalized_url"])
    url = str(row["normalized_url"])
    excerpt = str(row["clean_text"])[:max_chars]

    user_prompt = (
        f"Título: {title}\n"
        f"URL: {url}\n"
        f"Tópicos existentes na base: {taxonomy_line}\n\n"
        f"--- CONTEÚDO ---\n{excerpt}\n--- FIM ---"
    )

    llm_resp, provenance = router.invoke_json(
        task=TaskKind.CATALOG,
        privacy_classes=[privacy_class],
        system_prompt=CATALOG_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        source_hashes=[snapshot_sha],
        prompt_version=CATALOG_PROMPT_VERSION,
        temperature=0.0,
        max_tokens=450,
        privacy_override=privacy_override,
    )

    if llm_resp.parsed_json is None:
        raise ValueError(
            f"Modelo de catálogo {provenance.model!r} não retornou JSON válido: "
            f"{llm_resp.cleaned_text[:180]!r}"
        )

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
            f"Favorito {bookmark_id!r} descartado como página de login na triagem."
        )

    output = CatalogOutput.model_validate(llm_resp.parsed_json)
    summary_md = (
        f"## Triagem de Catálogo (`{output.operational_value}`)\n\n{output.short_summary}\n"
    )

    synth_id, version = repo.record_synthesis_version(
        target_type=SynthesisTargetType.BOOKMARK,
        target_id=bookmark_id,
        summary_md=summary_md,
        provenance=provenance,
        relations=[],
        citations=[],
    )

    assigned: list[str] = []
    for raw_topic in output.topics[:3]:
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
            confidence=0.7,
            provenance=provenance,
        ):
            assigned.append(t_slug)

    return CatalogItemResult(
        bookmark_id=bookmark_id,
        synthesis_id=synth_id,
        version=version,
        operational_value=output.operational_value,
        topics_assigned=assigned,
        provenance=provenance,
        latency_ms=llm_resp.latency_ms,
    )


def catalog_pending_batch(
    repo: FoundationRepository,
    router: AIRouter,
    *,
    max_items: int = 20,
    max_chars: int = 2500,
) -> CatalogBatchSummary:
    """Cataloga em lote favoritos já extraídos que ainda não possuem nenhuma síntese/triagem."""
    with repo.db.transaction() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT b.id
            FROM bookmarks b
            JOIN snapshots s ON s.bookmark_id = b.id
            JOIN extractions e ON e.snapshot_id = s.id
            LEFT JOIN syntheses syn
                ON syn.target_type = 'bookmark' AND syn.target_id = b.id
            WHERE b.capture_status = 'capturado'
              AND syn.id IS NULL
            ORDER BY b.created_at ASC
            LIMIT ?
            """,
            (max_items,),
        ).fetchall()

        job_id = f"job_{uuid.uuid4().hex[:16]}"
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO processing_jobs (
                id, stage, status, max_items, processed_items, created_at, updated_at
            ) VALUES (?, 'catalog', ?, ?, 0, ?, ?)
            """,
            (job_id, JobStatus.EM_EXECUCAO.value, max_items, now, now),
        )

    existing_topics = [t.slug for t in list_topics(repo)[:40]]
    processed = 0
    cataloged = 0
    discarded_login = 0
    failed = 0

    for row in rows:
        bm_id = str(row["id"])
        processed += 1
        try:
            catalog_bookmark(
                repo,
                router,
                bm_id,
                max_chars=max_chars,
                existing_topics=existing_topics,
            )
            cataloged += 1
        except LoginPageDiscardedError:
            discarded_login += 1
        except Exception:
            failed += 1

        with repo.db.transaction() as conn:
            conn.execute(
                """
                UPDATE processing_jobs
                SET processed_items = ?, cursor_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    processed,
                    json.dumps({"last_bookmark_id": bm_id}),
                    datetime.now(UTC).isoformat(),
                    job_id,
                ),
            )

    with repo.db.transaction() as conn:
        conn.execute(
            "UPDATE processing_jobs SET status = ?, updated_at = ? WHERE id = ?",
            (JobStatus.CONCLUIDO.value, datetime.now(UTC).isoformat(), job_id),
        )

    return CatalogBatchSummary(
        job_id=job_id,
        processed=processed,
        cataloged=cataloged,
        discarded_login=discarded_login,
        failed=failed,
    )
