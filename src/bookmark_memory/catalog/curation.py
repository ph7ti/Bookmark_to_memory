"""Curadoria humana, dossiê completo, espelho Markdown de uma via e importação Obsidian.

Implementa estritamente PROJECT.md §16 e §18:
- SQLite é o dono da verdade; Markdown/Obsidian é espelho gerado de uma via.
- Exportação não inclui HTML bruto do snapshot por padrão (PROJECT.md §10).
- Edições no Obsidian nunca voltam automaticamente; exigem importação explícita registrada
  como dado humano em `user_evaluations` com `source_origin` identificando o arquivo.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from bookmark_memory.catalog.topics import slugify
from bookmark_memory.domain.enums import CaptureStatus, PrivacyClass
from bookmark_memory.storage.repository import FoundationRepository


@dataclass(frozen=True, slots=True)
class BookmarkDossier:
    """Visão operacional consolidada de um favorito e toda sua rastreabilidade."""

    bookmark_id: str
    normalized_url: str
    original_url: str
    privacy_class: PrivacyClass
    capture_status: CaptureStatus
    duplicate_group_id: str | None
    created_at: str
    updated_at: str
    source_refs: list[dict[str, Any]]
    user_evaluation: dict[str, Any] | None
    snapshots: list[dict[str, Any]]
    latest_extraction: dict[str, Any] | None
    topics: list[dict[str, Any]]
    mirrors: list[dict[str, Any]]
    synthesis_count: int


@dataclass(frozen=True, slots=True)
class ImportedNoteResult:
    bookmark_id: str
    source_origin: str
    why_saved: str
    confidence_level: int | None
    still_relevant: bool


def inspect_bookmark(repo: FoundationRepository, bookmark_id: str) -> BookmarkDossier:
    """Carrega o dossiê completo de um favorito a partir do SQLite."""
    with repo.db.transaction() as conn:
        bm = conn.execute(
            "SELECT * FROM bookmarks WHERE id = ?",
            (bookmark_id,),
        ).fetchone()
        if bm is None:
            raise KeyError(f"Favorito {bookmark_id!r} não encontrado.")

        refs = [
            dict(r)
            for r in conn.execute(
                """
                SELECT r.*, sp.kind AS profile_kind, sp.label AS profile_label
                FROM bookmark_source_refs r
                JOIN source_profiles sp ON sp.id = r.source_profile_id
                WHERE r.bookmark_id = ?
                ORDER BY r.last_seen_at DESC
                """,
                (bookmark_id,),
            ).fetchall()
        ]

        eval_row = conn.execute(
            "SELECT * FROM user_evaluations WHERE bookmark_id = ?",
            (bookmark_id,),
        ).fetchone()

        snaps = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, content_sha256, content_type, byte_size, compressed_size,
                       final_url, http_status, capture_method, page_published_at, captured_at
                FROM snapshots
                WHERE bookmark_id = ?
                ORDER BY captured_at DESC
                """,
                (bookmark_id,),
            ).fetchall()
        ]

        ext_row = conn.execute(
            """
            SELECT e.*
            FROM extractions e
            JOIN snapshots s ON s.id = e.snapshot_id
            WHERE s.bookmark_id = ?
            ORDER BY s.captured_at DESC, e.created_at DESC
            LIMIT 1
            """,
            (bookmark_id,),
        ).fetchone()
        latest_ext = dict(ext_row) if ext_row else None
        if latest_ext is not None:
            latest_ext["detected_tech"] = json.loads(latest_ext.pop("detected_tech_json") or "[]")
            latest_ext["alternate_urls"] = json.loads(latest_ext.pop("alternate_urls_json") or "[]")

        topics = [
            dict(r)
            for r in conn.execute(
                """
                SELECT t.slug, t.name, t.curated_by_human, bt.assigned_by, bt.confidence
                FROM bookmark_topics bt
                JOIN topics t ON t.id = bt.topic_id
                WHERE bt.bookmark_id = ?
                ORDER BY t.slug ASC
                """,
                (bookmark_id,),
            ).fetchall()
        ]

        mirrors: list[dict[str, Any]] = []
        if bm["duplicate_group_id"]:
            mirrors = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, normalized_url, capture_status
                    FROM bookmarks
                    WHERE duplicate_group_id = ? AND id != ?
                    ORDER BY created_at ASC
                    """,
                    (bm["duplicate_group_id"], bookmark_id),
                ).fetchall()
            ]

        syn_count_row = conn.execute(
            """
            SELECT COUNT(*) AS c FROM syntheses
            WHERE target_type = 'bookmark' AND target_id = ?
            """,
            (bookmark_id,),
        ).fetchone()

    return BookmarkDossier(
        bookmark_id=str(bm["id"]),
        normalized_url=str(bm["normalized_url"]),
        original_url=str(bm["original_url"]),
        privacy_class=PrivacyClass(bm["privacy_class"]),
        capture_status=CaptureStatus(bm["capture_status"]),
        duplicate_group_id=bm["duplicate_group_id"],
        created_at=str(bm["created_at"]),
        updated_at=str(bm["updated_at"]),
        source_refs=refs,
        user_evaluation=dict(eval_row) if eval_row else None,
        snapshots=snaps,
        latest_extraction=latest_ext,
        topics=topics,
        mirrors=mirrors,
        synthesis_count=int(syn_count_row["c"]),
    )


def render_bookmark_markdown(dossier: BookmarkDossier) -> str:
    """Gera espelho Markdown de uma via (compatível com Obsidian) sem expor snapshot bruto."""
    title = (
        (dossier.latest_extraction or {}).get("title")
        or (dossier.source_refs[0]["title"] if dossier.source_refs else None)
        or dossier.normalized_url
    )
    latest_snap = dossier.snapshots[0] if dossier.snapshots else None
    eval_data = dossier.user_evaluation or {}
    topic_slugs = [t["slug"] for t in dossier.topics]
    detected_tech = (dossier.latest_extraction or {}).get("detected_tech", [])

    frontmatter: dict[str, Any] = {
        "bookmark_id": dossier.bookmark_id,
        "normalized_url": dossier.normalized_url,
        "privacy_class": dossier.privacy_class.value,
        "capture_status": dossier.capture_status.value,
        "snapshot_sha256": latest_snap["content_sha256"] if latest_snap else None,
        "captured_at": latest_snap["captured_at"] if latest_snap else None,
        "topics": topic_slugs,
        "detected_tech": detected_tech,
        "why_saved": eval_data.get("why_saved", ""),
        "confidence_level": eval_data.get("confidence_level"),
        "still_relevant": bool(eval_data.get("still_relevant", 1)),
        "mirror_mode": "one_way_generated",
        "source_of_truth": "sqlite",
    }

    fm_yaml = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()

    lines: list[str] = [
        "---",
        fm_yaml,
        "---",
        "",
        f"# {title}",
        "",
        f"- **URL canônica:** {dossier.normalized_url}",
        f"- **Privacidade:** `{dossier.privacy_class.value}` | "
        f"**Captura:** `{dossier.capture_status.value}`",
    ]
    if latest_snap:
        lines.append(
            f"- **Último snapshot:** `{latest_snap['content_sha256'][:16]}` "
            f"(capturado em `{latest_snap['captured_at']}`)"
        )
    if topic_slugs:
        lines.append(f"- **Tópicos:** {', '.join(f'`{t}`' for t in topic_slugs)}")
    if detected_tech:
        lines.append(f"- **Tecnologias:** {', '.join(f'`{t}`' for t in detected_tech)}")

    lines.extend(["", "## Avaliação do usuário", ""])
    if eval_data.get("why_saved"):
        lines.append(f"- **Por que foi salvo:** {eval_data['why_saved']}")
    if eval_data.get("confidence_level") is not None:
        lines.append(f"- **Confiança humana:** {eval_data['confidence_level']}/5")
    if eval_data.get("personal_notes"):
        lines.extend(["", str(eval_data["personal_notes"])])
    else:
        lines.append("_Sem notas pessoais registradas ainda._")

    if dossier.mirrors:
        lines.extend(["", "## Espelhos no grupo de duplicatas", ""])
        for m in dossier.mirrors:
            lines.append(f"- `{m['id']}` — {m['normalized_url']}")

    lines.extend(
        [
            "",
            "---",
            "_Espelho gerado de uma via pelo Bookmark_to_memory. "
            "Para promover edições humanas de volta à base SQLite, "
            "execute `b2m import-note <arquivo.md>`._",
            "",
        ]
    )
    return "\n".join(lines)


def export_bookmark_markdown(
    repo: FoundationRepository,
    bookmark_id: str,
    output_dir: Path,
) -> Path:
    """Exporta um espelho Markdown de uma via para o diretório informado (ex.: vault Obsidian)."""
    dossier = inspect_bookmark(repo, bookmark_id)
    output_dir.mkdir(parents=True, exist_ok=True)

    title = (
        (dossier.latest_extraction or {}).get("title")
        or (dossier.source_refs[0]["title"] if dossier.source_refs else None)
        or bookmark_id
    )
    try:
        base_slug = slugify(str(title))[:60]
    except ValueError:
        base_slug = "bookmark"

    short_id = bookmark_id.replace("bm_", "")[:8]
    target = output_dir / f"{base_slug}-{short_id}.md"
    target.write_text(render_bookmark_markdown(dossier), encoding="utf-8")
    return target


def _split_frontmatter(markdown_text: str) -> tuple[dict[str, Any], str]:
    stripped = markdown_text.lstrip("\ufeff")
    if not stripped.startswith("---\n") and not stripped.startswith("---\r\n"):
        return {}, markdown_text.strip()

    parts = stripped.split("---", 2)
    if len(parts) < 3:
        return {}, markdown_text.strip()

    fm_raw = parts[1]
    body = parts[2].strip()
    loaded = yaml.safe_load(fm_raw)
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ValueError("Frontmatter YAML inválido: esperado mapeamento chave-valor.")
    return loaded, body


def import_human_note_from_markdown(
    repo: FoundationRepository,
    markdown_path: Path,
    *,
    bookmark_id: str | None = None,
) -> ImportedNoteResult:
    """Importação explícita de edição humana/Obsidian para `user_evaluations` (PROJECT.md §16).

    - Nunca altera snapshots, extrações ou sínteses.
    - Registra obrigatoriamente `source_origin = 'obsidian_import:<caminho_absoluto>'`.
    """
    raw = markdown_path.read_text(encoding="utf-8")
    fm, body = _split_frontmatter(raw)

    resolved_bm_id = bookmark_id or str(fm.get("bookmark_id") or "").strip()
    if not resolved_bm_id:
        raise ValueError(
            "bookmark_id não informado nem encontrado no frontmatter YAML do arquivo Markdown."
        )

    why_saved = str(fm.get("why_saved") or "").strip()
    raw_conf = fm.get("confidence_level")
    confidence_level = int(raw_conf) if raw_conf is not None and str(raw_conf).strip() else None
    still_relevant = bool(fm.get("still_relevant", True))

    source_origin = f"obsidian_import:{markdown_path.resolve()}"
    repo.save_user_evaluation(
        bookmark_id=resolved_bm_id,
        why_saved=why_saved,
        confidence_level=confidence_level,
        still_relevant=still_relevant,
        personal_notes=body,
        source_origin=source_origin,
    )

    return ImportedNoteResult(
        bookmark_id=resolved_bm_id,
        source_origin=source_origin,
        why_saved=why_saved,
        confidence_level=confidence_level,
        still_relevant=still_relevant,
    )
