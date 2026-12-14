"""Embeddings e busca híbrida (FTS5 BM25 + similaridade vetorial via RRF — PROJECT.md §22)."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import UTC, datetime

from bookmark_memory.ai.providers import OpenAICompatibleProvider
from bookmark_memory.catalog.search import (
    SearchFilters,
    SearchHit,
    rrf_fuse,
    search_bookmarks,
)
from bookmark_memory.storage.repository import FoundationRepository

LOCAL_HASH_EMBEDDING_MODEL = "local-char3-256d"
LOCAL_HASH_DIMENSIONS = 256

_WORD_RE = re.compile(r"[a-z0-9À-ÿ_]{2,}", re.IGNORECASE)


def compute_local_hash_embedding(
    text: str,
    *,
    dimensions: int = LOCAL_HASH_DIMENSIONS,
) -> list[float]:
    """Vetor determinístico normalizado L2 sobre tokens + trigramas de caracteres.

    Funciona 100% offline sem modelo externo, permitindo busca híbrida imediata quando
    o servidor local não hospeda um endpoint `/embeddings` dedicado.
    """
    vec = [0.0] * dimensions
    tokens = _WORD_RE.findall(text.lower())
    features: list[str] = []
    for tok in tokens:
        features.append(f"w:{tok}")
        padded = f"^{tok}$"
        for i in range(max(0, len(padded) - 2)):
            features.append(f"c:{padded[i : i + 3]}")

    if not features:
        return vec

    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=4).digest()
        h = int.from_bytes(digest, "big")
        idx = h % dimensions
        sign = 1.0 if (h & 1) == 0 else -1.0
        vec[idx] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        vec = [v / norm for v in vec]
    return vec


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def index_embeddings(
    repo: FoundationRepository,
    *,
    provider: OpenAICompatibleProvider | None = None,
) -> int:
    """Indexa embeddings para extrações mais recentes ainda não vetorizadas."""
    model_name = provider.config.model if provider is not None else LOCAL_HASH_EMBEDDING_MODEL
    now = datetime.now(UTC).isoformat()

    with repo.db.transaction() as conn:
        rows = conn.execute(
            """
            SELECT e.id AS extraction_id, s.bookmark_id, e.title, e.clean_text
            FROM extractions e
            JOIN snapshots s ON s.id = e.snapshot_id
            LEFT JOIN extraction_embeddings emb
                ON emb.extraction_id = e.id AND emb.embedding_model = ?
            WHERE emb.extraction_id IS NULL
            ORDER BY s.captured_at DESC
            """,
            (model_name,),
        ).fetchall()

    if not rows:
        return 0

    indexed = 0
    for row in rows:
        text = f"{row['title'] or ''}\n{row['clean_text'] or ''}".strip()[:8000]
        if provider is not None:
            vector = provider.embed([text])[0]
        else:
            vector = compute_local_hash_embedding(text)

        with repo.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO extraction_embeddings (
                    extraction_id, bookmark_id, embedding_model, dimensions, vector_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(extraction_id, embedding_model) DO UPDATE SET
                    vector_json = excluded.vector_json,
                    dimensions = excluded.dimensions,
                    created_at = excluded.created_at
                """,
                (
                    row["extraction_id"],
                    row["bookmark_id"],
                    model_name,
                    len(vector),
                    json.dumps(vector),
                    now,
                ),
            )
        indexed += 1

    return indexed


def hybrid_search_bookmarks(
    repo: FoundationRepository,
    filters: SearchFilters,
    *,
    embedding_provider: OpenAICompatibleProvider | None = None,
    rrf_k: int = 60,
) -> list[SearchHit]:
    """Busca híbrida: combina ranking FTS5 (BM25) + ranking vetorial via Reciprocal Rank Fusion."""
    if not (filters.query or "").strip():
        return search_bookmarks(repo, filters)

    # 1. Ranking FTS5
    fts_hits = search_bookmarks(
        repo,
        SearchFilters(
            query=filters.query,
            topic=filters.topic,
            tech=filters.tech,
            privacy_class=filters.privacy_class,
            capture_status=filters.capture_status,
            only_relevant=filters.only_relevant,
            min_confidence=filters.min_confidence,
            deduplicate_groups=filters.deduplicate_groups,
            limit=max(50, filters.limit * 3),
            offset=0,
        ),
    )

    # 2. Candidatos elegíveis pelos mesmos filtros estruturados (sem MATCH FTS5)
    structural_hits = search_bookmarks(
        repo,
        SearchFilters(
            query=None,
            topic=filters.topic,
            tech=filters.tech,
            privacy_class=filters.privacy_class,
            capture_status=filters.capture_status,
            only_relevant=filters.only_relevant,
            min_confidence=filters.min_confidence,
            deduplicate_groups=filters.deduplicate_groups,
            limit=500,
            offset=0,
        ),
    )
    hit_by_id: dict[str, SearchHit] = {h.bookmark_id: h for h in structural_hits}
    for h in fts_hits:
        hit_by_id[h.bookmark_id] = h

    model_name = (
        embedding_provider.config.model
        if embedding_provider is not None
        else LOCAL_HASH_EMBEDDING_MODEL
    )
    query_vec = (
        embedding_provider.embed([filters.query or ""])[0]
        if embedding_provider is not None
        else compute_local_hash_embedding(filters.query or "")
    )

    with repo.db.transaction() as conn:
        emb_rows = conn.execute(
            """
            SELECT bookmark_id, vector_json
            FROM extraction_embeddings
            WHERE embedding_model = ?
            """,
            (model_name,),
        ).fetchall()

    vec_scored: list[tuple[str, float]] = []
    for row in emb_rows:
        bm_id = str(row["bookmark_id"])
        if bm_id not in hit_by_id:
            continue
        vec = [float(v) for v in json.loads(row["vector_json"])]
        sim = cosine_similarity(query_vec, vec)
        if sim > 0.05:
            vec_scored.append((bm_id, sim))

    vec_scored.sort(key=lambda item: (-item[1], item[0]))
    fts_ranking = [h.bookmark_id for h in fts_hits]
    vec_ranking = [bm_id for bm_id, _ in vec_scored]

    if not vec_ranking:
        return fts_hits[filters.offset : filters.offset + filters.limit]

    fused = rrf_fuse([fts_ranking, vec_ranking], k=rrf_k)
    ordered_hits = [hit_by_id[bm_id] for bm_id, _ in fused if bm_id in hit_by_id]
    return ordered_hits[filters.offset : filters.offset + filters.limit]
