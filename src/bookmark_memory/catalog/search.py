"""Busca textual FTS5 (BM25 + snippets + filtros estruturados) e fusão RRF (PROJECT.md §6, §22).

Etapa 3 entrega FTS5 + filtros estruturados; `rrf_fuse` já prepara a combinação com
busca vetorial híbrida da Etapa 4 sem quebrar o contrato de busca.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from bookmark_memory.domain.enums import CaptureStatus, PrivacyClass
from bookmark_memory.storage.repository import FoundationRepository

_TOKEN_RE = re.compile(r'"[^"]+"|[^\s]+')
_SAFE_TERM_RE = re.compile(r"^[a-zA-Z0-9À-ÿ_]+$")


@dataclass(frozen=True, slots=True)
class SearchFilters:
    """Filtros combináveis para consulta à memória operacional."""

    query: str | None = None
    topic: str | None = None
    tech: str | None = None
    privacy_class: PrivacyClass | None = None
    capture_status: CaptureStatus | None = None
    only_relevant: bool = False
    min_confidence: int | None = None
    deduplicate_groups: bool = True
    limit: int = 20
    offset: int = 0


@dataclass(frozen=True, slots=True)
class SearchHit:
    """Resultado rastreável de consulta (Caso de uso 1 — PROJECT.md §6)."""

    bookmark_id: str
    normalized_url: str
    title: str
    snippet: str
    bm25_score: float | None
    privacy_class: PrivacyClass
    capture_status: CaptureStatus
    captured_at: str | None
    page_published_at: str | None
    snapshot_sha256: str | None
    topics: list[str] = field(default_factory=list)
    detected_tech: list[str] = field(default_factory=list)
    why_saved: str | None = None
    confidence_level: int | None = None
    still_relevant: bool | None = None
    duplicate_group_id: str | None = None
    mirror_count: int = 0


def sanitize_fts_query(raw_query: str) -> str:
    """Converte consulta do usuário em expressão FTS5 segura (preserva frases entre aspas)."""
    cleaned = raw_query.strip()
    if not cleaned:
        return ""

    parts: list[str] = []
    for token in _TOKEN_RE.findall(cleaned):
        if token.startswith('"') and token.endswith('"') and len(token) >= 2:
            inner = token[1:-1].replace('"', '""').strip()
            if inner:
                parts.append(f'"{inner}"')
            continue

        upper = token.upper()
        if upper in {"AND", "OR", "NOT"} and parts:
            parts.append(upper)
            continue

        # Prefixo explícito (ex.: postgr*)
        if token.endswith("*") and len(token) > 1 and _SAFE_TERM_RE.match(token[:-1]):
            parts.append(token)
            continue

        # Termos com pontuação (ex.: systemd.service, pg-repack) são citados com segurança
        if _SAFE_TERM_RE.match(token):
            parts.append(token)
        else:
            escaped = token.replace('"', '""')
            parts.append(f'"{escaped}"')

    # Evita operador pendurado no final
    while parts and parts[-1] in {"AND", "OR", "NOT"}:
        parts.pop()

    return " ".join(parts)


def rrf_fuse(
    ranked_lists: Sequence[Sequence[str]],
    *,
    k: int = 60,
) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion (RRF) determinístico para busca híbrida (FTS5 + vetorial)."""
    scores: dict[str, float] = {}
    for ranking in ranked_lists:
        for rank, item_id in enumerate(ranking, start=1):
            scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))


def reindex_fts(repo: FoundationRepository) -> int:
    """Reconstrói o índice `extractions_fts` deterministicamente a partir de `extractions`."""
    with repo.db.transaction() as conn:
        conn.execute("DELETE FROM extractions_fts")
        rows = conn.execute(
            """
            SELECT e.id AS extraction_id, s.bookmark_id, e.title, e.clean_text, e.detected_tech_json
            FROM extractions e
            JOIN snapshots s ON s.id = e.snapshot_id
            WHERE e.id = (
                SELECT e2.id
                FROM snapshots s2
                JOIN extractions e2 ON e2.snapshot_id = s2.id
                WHERE s2.bookmark_id = s.bookmark_id
                ORDER BY s2.captured_at DESC, e2.created_at DESC
                LIMIT 1
            )
            """
        ).fetchall()

        for row in rows:
            techs = json.loads(row["detected_tech_json"] or "[]")
            conn.execute(
                """
                INSERT INTO extractions_fts (
                    extraction_id, bookmark_id, title, clean_text, detected_tech
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    row["extraction_id"],
                    row["bookmark_id"],
                    row["title"] or "",
                    row["clean_text"] or "",
                    " ".join(str(t) for t in techs),
                ),
            )
    return len(rows)


def search_bookmarks(
    repo: FoundationRepository,
    filters: SearchFilters,
) -> list[SearchHit]:
    """Executa busca textual FTS5 (BM25) combinada com filtros estruturados no SQLite."""
    fts_expr = sanitize_fts_query(filters.query or "")
    where_clauses: list[str] = []
    params: list[object] = []

    if fts_expr:
        base_from = """
            FROM extractions_fts fts
            JOIN extractions e ON e.id = fts.extraction_id
            JOIN snapshots s ON s.id = e.snapshot_id
            JOIN bookmarks b ON b.id = s.bookmark_id
            LEFT JOIN user_evaluations ue ON ue.bookmark_id = b.id
            LEFT JOIN duplicate_groups dg ON dg.id = b.duplicate_group_id
        """
        select_extra = """
            snippet(extractions_fts, 3, '[', ']', '...', 18) AS snippet_text,
            bm25(extractions_fts, 0.0, 0.0, 4.0, 1.0, 2.0) AS rank_score
        """
        where_clauses.append("extractions_fts MATCH ?")
        params.append(fts_expr)
        order_by = "ORDER BY rank_score ASC, b.updated_at DESC"
    else:
        base_from = """
            FROM bookmarks b
            LEFT JOIN snapshots s ON s.id = (
                SELECT s2.id FROM snapshots s2
                WHERE s2.bookmark_id = b.id
                ORDER BY s2.captured_at DESC
                LIMIT 1
            )
            LEFT JOIN extractions e ON e.id = (
                SELECT e2.id FROM extractions e2
                WHERE e2.snapshot_id = s.id
                ORDER BY e2.created_at DESC
                LIMIT 1
            )
            LEFT JOIN user_evaluations ue ON ue.bookmark_id = b.id
            LEFT JOIN duplicate_groups dg ON dg.id = b.duplicate_group_id
        """
        select_extra = """
            COALESCE(substr(e.clean_text, 1, 200), '') AS snippet_text,
            NULL AS rank_score
        """
        order_by = "ORDER BY b.updated_at DESC"

    if filters.privacy_class is not None:
        where_clauses.append("b.privacy_class = ?")
        params.append(filters.privacy_class.value)

    if filters.capture_status is not None:
        where_clauses.append("b.capture_status = ?")
        params.append(filters.capture_status.value)

    if filters.only_relevant:
        where_clauses.append("COALESCE(ue.still_relevant, 1) = 1")

    if filters.min_confidence is not None:
        where_clauses.append("ue.confidence_level >= ?")
        params.append(filters.min_confidence)

    if filters.topic:
        where_clauses.append(
            """
            EXISTS (
                SELECT 1 FROM bookmark_topics bt
                JOIN topics t ON t.id = bt.topic_id
                WHERE bt.bookmark_id = b.id AND t.slug = ?
            )
            """
        )
        params.append(filters.topic.strip().lower())

    if filters.tech:
        where_clauses.append("LOWER(COALESCE(e.detected_tech_json, '[]')) LIKE ?")
        params.append(f'%"{filters.tech.strip().lower()}"%')

    if filters.deduplicate_groups:
        # Mostra apenas o favorito primário de cada grupo de duplicatas (ou favoritos sem grupo)
        where_clauses.append("(b.duplicate_group_id IS NULL OR dg.primary_bookmark_id = b.id)")

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    sql = f"""
        SELECT
            b.id AS bookmark_id,
            b.normalized_url,
            b.privacy_class,
            b.capture_status,
            b.duplicate_group_id,
            COALESCE(
                e.title,
                (SELECT ref.title FROM bookmark_source_refs ref
                 WHERE ref.bookmark_id = b.id
                 ORDER BY ref.last_seen_at DESC LIMIT 1),
                b.normalized_url
            ) AS display_title,
            s.captured_at,
            COALESCE(e.published_at, s.page_published_at) AS page_published_at,
            s.content_sha256,
            COALESCE(e.detected_tech_json, '[]') AS detected_tech_json,
            ue.why_saved,
            ue.confidence_level,
            ue.still_relevant,
            (
                SELECT COUNT(*) - 1 FROM bookmarks b2
                WHERE b2.duplicate_group_id IS NOT NULL
                  AND b2.duplicate_group_id = b.duplicate_group_id
            ) AS mirror_count,
            {select_extra}
        {base_from}
        {where_sql}
        {order_by}
        LIMIT ? OFFSET ?
    """
    params.extend([filters.limit, filters.offset])

    with repo.db.transaction() as conn:
        rows = conn.execute(sql, params).fetchall()

        hits: list[SearchHit] = []
        for row in rows:
            bm_id = str(row["bookmark_id"])
            topic_rows = conn.execute(
                """
                SELECT t.slug FROM bookmark_topics bt
                JOIN topics t ON t.id = bt.topic_id
                WHERE bt.bookmark_id = ?
                ORDER BY t.slug ASC
                """,
                (bm_id,),
            ).fetchall()
            topics = [str(tr["slug"]) for tr in topic_rows]
            techs = [str(t) for t in json.loads(row["detected_tech_json"] or "[]")]
            still_rel = bool(row["still_relevant"]) if row["still_relevant"] is not None else None
            mirror_count = max(0, int(row["mirror_count"] or 0))

            hits.append(
                SearchHit(
                    bookmark_id=bm_id,
                    normalized_url=str(row["normalized_url"]),
                    title=str(row["display_title"]),
                    snippet=str(row["snippet_text"] or "").strip(),
                    bm25_score=float(row["rank_score"]) if row["rank_score"] is not None else None,
                    privacy_class=PrivacyClass(row["privacy_class"]),
                    capture_status=CaptureStatus(row["capture_status"]),
                    captured_at=row["captured_at"],
                    page_published_at=row["page_published_at"],
                    snapshot_sha256=row["content_sha256"],
                    topics=topics,
                    detected_tech=techs,
                    why_saved=row["why_saved"],
                    confidence_level=row["confidence_level"],
                    still_relevant=still_rel,
                    duplicate_group_id=row["duplicate_group_id"],
                    mirror_count=mirror_count,
                )
            )
    return hits
