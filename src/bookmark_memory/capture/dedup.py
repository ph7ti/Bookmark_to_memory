"""Deduplicação em 3 camadas: link canônico, hash exato de texto e SimHash (PROJECT.md §11)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from bookmark_memory.capture.extractor import hamming_distance
from bookmark_memory.domain.url_norm import normalize_url
from bookmark_memory.storage.repository import FoundationRepository


@dataclass(frozen=True, slots=True)
class DeduplicationSummary:
    groups_created: int
    bookmarks_grouped: int
    canonical_matches: int
    exact_text_matches: int
    simhash_matches: int


class _UnionFind:
    def __init__(self, items: list[str]) -> None:
        self.parent: dict[str, str] = {item: item for item in items}

    def find(self, x: str) -> str:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        self.parent[rb] = ra
        return True


def _safe_normalize(url: str | None) -> str | None:
    if not url:
        return None
    try:
        return normalize_url(url).normalized_url
    except ValueError:
        return None


def run_deduplication(
    repo: FoundationRepository,
    *,
    simhash_max_distance: int = 4,
    min_words_exact: int = 20,
    min_words_simhash: int = 40,
) -> DeduplicationSummary:
    """Agrupa favoritos duplicados usando canônico, SHA-256 do texto e SimHash.

    A síntese futura ocorre por grupo de duplicatas, não por URL isolada (PROJECT.md §11).
    """
    with repo.db.transaction() as conn:
        # Pega a extração mais recente de cada bookmark que possui extração
        rows = conn.execute(
            """
            SELECT
                b.id AS bookmark_id,
                b.normalized_url,
                b.created_at AS bookmark_created_at,
                e.text_sha256,
                e.simhash,
                e.canonical_url,
                e.word_count
            FROM bookmarks b
            JOIN snapshots s ON s.bookmark_id = b.id
            JOIN extractions e ON e.snapshot_id = s.id
            WHERE e.id = (
                SELECT e2.id
                FROM snapshots s2
                JOIN extractions e2 ON e2.snapshot_id = s2.id
                WHERE s2.bookmark_id = b.id
                ORDER BY s2.captured_at DESC, e2.created_at DESC
                LIMIT 1
            )
            ORDER BY b.created_at ASC
            """
        ).fetchall()

        if len(rows) < 2:
            return DeduplicationSummary(0, 0, 0, 0, 0)

        records = [dict(r) for r in rows]
        bm_ids = [str(r["bookmark_id"]) for r in records]
        uf = _UnionFind(bm_ids)
        reasons_by_pair: dict[tuple[str, str], set[str]] = {}

        def _link(a: str, b: str, reason: str) -> bool:
            key = (min(a, b), max(a, b))
            reasons_by_pair.setdefault(key, set()).add(reason)
            return uf.union(a, b)

        # 1. Links canônicos declarados pela página
        url_to_bm: dict[str, str] = {
            str(r["normalized_url"]): str(r["bookmark_id"]) for r in records
        }
        canonical_buckets: dict[str, list[str]] = {}
        canonical_matches = 0

        for rec in records:
            bm_id = str(rec["bookmark_id"])
            canon = _safe_normalize(rec["canonical_url"])
            if not canon:
                continue
            canonical_buckets.setdefault(canon, []).append(bm_id)
            if canon in url_to_bm and url_to_bm[canon] != bm_id:
                if _link(url_to_bm[canon], bm_id, "canonical_url"):
                    canonical_matches += 1

        for members in canonical_buckets.values():
            if len(members) > 1:
                first = members[0]
                for other in members[1:]:
                    if _link(first, other, "canonical_url"):
                        canonical_matches += 1

        # 2. Hash exato do texto limpo (detecta mesmo conteúdo em domínios distintos)
        text_buckets: dict[str, list[str]] = {}
        exact_matches = 0
        for rec in records:
            if int(rec["word_count"]) < min_words_exact:
                continue
            text_buckets.setdefault(str(rec["text_sha256"]), []).append(str(rec["bookmark_id"]))

        for members in text_buckets.values():
            if len(members) > 1:
                first = members[0]
                for other in members[1:]:
                    if _link(first, other, "exact_text_hash"):
                        exact_matches += 1

        # 3. Quase-duplicatas por SimHash (Hamming <= simhash_max_distance)
        simhash_candidates = [
            rec for rec in records if rec["simhash"] and int(rec["word_count"]) >= min_words_simhash
        ]
        simhash_matches = 0
        for i, rec_a in enumerate(simhash_candidates):
            for rec_b in simhash_candidates[i + 1 :]:
                bm_a = str(rec_a["bookmark_id"])
                bm_b = str(rec_b["bookmark_id"])
                if uf.find(bm_a) == uf.find(bm_b):
                    continue
                dist = hamming_distance(str(rec_a["simhash"]), str(rec_b["simhash"]))
                if dist <= simhash_max_distance:
                    if _link(bm_a, bm_b, f"simhash_d{dist}"):
                        simhash_matches += 1

        # Agrupa componentes conectados com >= 2 membros
        components: dict[str, list[dict[str, object]]] = {}
        for rec in records:
            root = uf.find(str(rec["bookmark_id"]))
            components.setdefault(root, []).append(rec)

        # Limpa grupos anteriores e grava os grupos atuais de forma limpa e idempotente
        conn.execute("UPDATE bookmarks SET duplicate_group_id = NULL")
        conn.execute("DELETE FROM duplicate_groups")

        now = datetime.now(UTC).isoformat()
        groups_created = 0
        bookmarks_grouped = 0

        for members in components.values():
            if len(members) < 2:
                continue

            member_ids = {str(m["bookmark_id"]) for m in members}
            # Escolhe fonte primária: se algum normalized_url coincide com canonical_url citado,
            # ele vence; caso contrário, o bookmark mais antigo.
            cited_canonicals = {
                c for m in members if (c := _safe_normalize(str(m["canonical_url"] or "")))
            }
            primary = next(
                (m for m in members if str(m["normalized_url"]) in cited_canonicals),
                members[0],
            )
            primary_id = str(primary["bookmark_id"])

            group_reasons: set[str] = set()
            for (a, b), rset in reasons_by_pair.items():
                if a in member_ids and b in member_ids:
                    group_reasons.update(rset)

            group_id = f"dup_{uuid.uuid4().hex[:16]}"
            conn.execute(
                """
                INSERT INTO duplicate_groups (id, primary_bookmark_id, reason, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (group_id, primary_id, ",".join(sorted(group_reasons)) or "matched", now),
            )
            for m in members:
                conn.execute(
                    "UPDATE bookmarks SET duplicate_group_id = ?, updated_at = ? WHERE id = ?",
                    (group_id, now, str(m["bookmark_id"])),
                )

            groups_created += 1
            bookmarks_grouped += len(members)

    return DeduplicationSummary(
        groups_created=groups_created,
        bookmarks_grouped=bookmarks_grouped,
        canonical_matches=canonical_matches,
        exact_text_matches=exact_matches,
        simhash_matches=simhash_matches,
    )
