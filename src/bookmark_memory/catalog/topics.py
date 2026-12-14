"""Gestão de tópicos curados por humano ou propostos por IA (PROJECT.md §8, §9)."""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from bookmark_memory.domain.contracts import Provenance
from bookmark_memory.storage.repository import FoundationRepository

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    """Converte um nome de tópico em slug determinístico ASCII lowercase."""
    normalized = unicodedata.normalize("NFKD", text)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = _NON_ALNUM_RE.sub("-", ascii_only).strip("-")
    if not slug:
        raise ValueError(f"Não foi possível gerar slug válido para {text!r}.")
    return slug


@dataclass(frozen=True, slots=True)
class TopicInfo:
    id: str
    slug: str
    name: str
    description: str
    curated_by_human: bool
    bookmark_count: int


def create_or_get_topic(
    repo: FoundationRepository,
    *,
    name: str,
    description: str = "",
    curated_by_human: bool = True,
    slug: str | None = None,
) -> TopicInfo:
    """Cria ou recupera tópico por slug. Curadoria humana nunca é rebaixada por IA."""
    resolved_slug = slugify(slug or name)
    now = datetime.now(UTC).isoformat()

    with repo.db.transaction() as conn:
        existing = conn.execute(
            "SELECT id, slug, name, description, curated_by_human FROM topics WHERE slug = ?",
            (resolved_slug,),
        ).fetchone()

        if existing is None:
            topic_id = f"top_{uuid.uuid4().hex[:16]}"
            conn.execute(
                """
                INSERT INTO topics (id, slug, name, description, curated_by_human, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    topic_id,
                    resolved_slug,
                    name.strip(),
                    description.strip(),
                    1 if curated_by_human else 0,
                    now,
                ),
            )
            return TopicInfo(
                id=topic_id,
                slug=resolved_slug,
                name=name.strip(),
                description=description.strip(),
                curated_by_human=curated_by_human,
                bookmark_count=0,
            )

        topic_id = str(existing["id"])
        is_human = bool(existing["curated_by_human"])
        # Se humano estiver curando um tópico antes proposto por IA, promove para curado
        if curated_by_human and not is_human:
            conn.execute(
                "UPDATE topics SET curated_by_human = 1, name = ?, description = ? WHERE id = ?",
                (
                    name.strip() or existing["name"],
                    description.strip() or existing["description"],
                    topic_id,
                ),
            )
            is_human = True

        count_row = conn.execute(
            "SELECT COUNT(*) AS c FROM bookmark_topics WHERE topic_id = ?",
            (topic_id,),
        ).fetchone()
        return TopicInfo(
            id=topic_id,
            slug=str(existing["slug"]),
            name=name.strip() if curated_by_human else str(existing["name"]),
            description=description.strip() if curated_by_human else str(existing["description"]),
            curated_by_human=is_human,
            bookmark_count=int(count_row["c"]),
        )


def assign_topic(
    repo: FoundationRepository,
    *,
    bookmark_id: str,
    topic_slug: str,
    assigned_by: str = "human",
    confidence: float | None = None,
    provenance: Provenance | None = None,
) -> bool:
    """Associa um tópico a um favorito respeitando soberania humana (PROJECT.md §8).

    Retorna `True` se a associação foi gravada/atualizada; `False` se uma proposta de IA
    foi ignorada por já existir curadoria humana para o mesmo par `(bookmark, topic)`.
    """
    if assigned_by not in {"human", "ai"}:
        raise ValueError("assigned_by deve ser 'human' ou 'ai'.")
    if assigned_by == "ai" and provenance is None:
        raise ValueError("Atribuição de tópico por IA exige 'provenance' obrigatória.")

    resolved_slug = slugify(topic_slug)
    now = datetime.now(UTC).isoformat()

    with repo.db.transaction() as conn:
        topic_row = conn.execute(
            "SELECT id FROM topics WHERE slug = ?",
            (resolved_slug,),
        ).fetchone()
        if topic_row is None:
            raise KeyError(f"Tópico {resolved_slug!r} não encontrado.")
        topic_id = str(topic_row["id"])

        existing = conn.execute(
            """
            SELECT assigned_by FROM bookmark_topics
            WHERE bookmark_id = ? AND topic_id = ?
            """,
            (bookmark_id, topic_id),
        ).fetchone()

        # Dado humano é soberano: IA nunca sobrescreve atribuição humana
        if existing is not None and existing["assigned_by"] == "human" and assigned_by == "ai":
            return False

        prov_id = repo._insert_provenance(conn, provenance) if provenance is not None else None

        conn.execute(
            """
            INSERT INTO bookmark_topics (
                bookmark_id, topic_id, assigned_by, confidence, provenance_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(bookmark_id, topic_id) DO UPDATE SET
                assigned_by = excluded.assigned_by,
                confidence = excluded.confidence,
                provenance_id = excluded.provenance_id,
                created_at = excluded.created_at
            """,
            (bookmark_id, topic_id, assigned_by, confidence, prov_id, now),
        )
    return True


def unassign_topic(repo: FoundationRepository, *, bookmark_id: str, topic_slug: str) -> bool:
    """Remove associação entre favorito e tópico."""
    resolved_slug = slugify(topic_slug)
    with repo.db.transaction() as conn:
        cur = conn.execute(
            """
            DELETE FROM bookmark_topics
            WHERE bookmark_id = ?
              AND topic_id = (SELECT id FROM topics WHERE slug = ?)
            """,
            (bookmark_id, resolved_slug),
        )
        return cur.rowcount > 0


def list_topics(repo: FoundationRepository) -> list[TopicInfo]:
    """Lista todos os tópicos ordenados por quantidade de favoritos e slug."""
    with repo.db.transaction() as conn:
        rows = conn.execute(
            """
            SELECT
                t.id, t.slug, t.name, t.description, t.curated_by_human,
                COUNT(bt.bookmark_id) AS bm_count
            FROM topics t
            LEFT JOIN bookmark_topics bt ON bt.topic_id = t.id
            GROUP BY t.id
            ORDER BY bm_count DESC, t.slug ASC
            """
        ).fetchall()
        return [
            TopicInfo(
                id=str(r["id"]),
                slug=str(r["slug"]),
                name=str(r["name"]),
                description=str(r["description"]),
                curated_by_human=bool(r["curated_by_human"]),
                bookmark_count=int(r["bm_count"]),
            )
            for r in rows
        ]


def suggest_topics_from_metadata(repo: FoundationRepository, bookmark_id: str) -> list[str]:
    """Sugere slugs de tópicos de forma determinística usando pastas do navegador e tecnologias."""
    suggestions: set[str] = set()
    with repo.db.transaction() as conn:
        ref_rows = conn.execute(
            "SELECT folder_path FROM bookmark_source_refs WHERE bookmark_id = ?",
            (bookmark_id,),
        ).fetchall()
        for r in ref_rows:
            for segment in str(r["folder_path"] or "").split("/"):
                segment = segment.strip()
                if segment:
                    try:
                        suggestions.add(slugify(segment))
                    except ValueError:
                        continue

        ext_row = conn.execute(
            """
            SELECT e.detected_tech_json
            FROM snapshots s
            JOIN extractions e ON e.snapshot_id = s.id
            WHERE s.bookmark_id = ?
            ORDER BY s.captured_at DESC, e.created_at DESC
            LIMIT 1
            """,
            (bookmark_id,),
        ).fetchone()
        if ext_row:
            for tech in json.loads(ext_row["detected_tech_json"] or "[]"):
                try:
                    suggestions.add(slugify(str(tech)))
                except ValueError:
                    continue

    return sorted(suggestions)
