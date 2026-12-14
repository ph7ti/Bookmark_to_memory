"""Importação de favoritos a partir de arquivo HTML (formato Netscape Bookmark).

Caminho oficial alternativo para desktop sem extensão e contexto móvel (PROJECT.md §7, §18).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

from bookmark_memory.storage.repository import FoundationRepository


@dataclass(frozen=True, slots=True)
class ParsedHtmlBookmark:
    """Um favorito extraído de um arquivo HTML exportado por navegador."""

    url: str
    title: str
    folder_path: str
    browser_created_at: str | None
    synthetic_guid: str


class _NetscapeBookmarkParser(HTMLParser):
    """Parser tolerante para arquivos `bookmarks.html` de Chrome, Firefox, Edge e Safari."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._folder_stack: list[str] = []
        self._pending_folder_name: str | None = None
        self._in_h3 = False
        self._h3_chunks: list[str] = []
        self._in_a = False
        self._a_href: str | None = None
        self._a_add_date: str | None = None
        self._a_chunks: list[str] = []
        self.items: list[ParsedHtmlBookmark] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if lowered == "dl":
            if self._pending_folder_name is not None:
                self._folder_stack.append(self._pending_folder_name)
                self._pending_folder_name = None
            else:
                self._folder_stack.append("")
        elif lowered == "h3":
            self._in_h3 = True
            self._h3_chunks = []
        elif lowered == "a":
            href = attr_map.get("href", "").strip()
            if href:
                self._in_a = True
                self._a_href = href
                self._a_add_date = attr_map.get("add_date", "").strip() or None
                self._a_chunks = []

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered == "h3" and self._in_h3:
            self._in_h3 = False
            name = "".join(self._h3_chunks).strip()
            self._pending_folder_name = name
        elif lowered == "a" and self._in_a:
            self._in_a = False
            url = (self._a_href or "").strip()
            title = "".join(self._a_chunks).strip() or url
            folder = "/".join(part for part in self._folder_stack if part)
            created_iso = _parse_add_date(self._a_add_date)
            guid_seed = f"{folder}\0{url}".encode()
            synthetic_guid = f"html_{hashlib.sha256(guid_seed).hexdigest()[:24]}"
            if url:
                self.items.append(
                    ParsedHtmlBookmark(
                        url=url,
                        title=title,
                        folder_path=folder,
                        browser_created_at=created_iso,
                        synthetic_guid=synthetic_guid,
                    )
                )
            self._a_href = None
            self._a_add_date = None
            self._a_chunks = []
        elif lowered == "dl":
            if self._folder_stack:
                self._folder_stack.pop()

    def handle_data(self, data: str) -> None:
        if self._in_h3:
            self._h3_chunks.append(data)
        elif self._in_a:
            self._a_chunks.append(data)


def _parse_add_date(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        ts = int(raw)
        # Alguns exportadores usam milissegundos ou microssegundos
        if ts > 10**14:
            ts = ts // 1_000_000
        elif ts > 10**11:
            ts = ts // 1_000
        return datetime.fromtimestamp(ts, tz=UTC).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def parse_bookmarks_html(html_text: str) -> list[ParsedHtmlBookmark]:
    """Extrai favoritos e estrutura de pastas de um arquivo Netscape HTML."""
    parser = _NetscapeBookmarkParser()
    parser.feed(html_text)
    parser.close()
    return parser.items


@dataclass(frozen=True, slots=True)
class HtmlImportSummary:
    profile_id: str
    total_parsed: int
    created_bookmarks: int
    existing_bookmarks: int
    skipped_invalid: int


def import_bookmarks_html_file(
    repo: FoundationRepository,
    file_path: Path,
    *,
    profile_id: str = "html-import-default",
    label: str | None = None,
) -> HtmlImportSummary:
    """Importa um arquivo HTML de favoritos de forma idempotente para o SQLite."""
    html_text = file_path.read_text(encoding="utf-8", errors="replace")
    parsed = parse_bookmarks_html(html_text)

    repo.register_source_profile(
        profile_id=profile_id,
        kind="html_import",
        label=label or f"HTML Import ({file_path.name})",
    )

    created = 0
    existing = 0
    skipped = 0

    for item in parsed:
        try:
            res = repo.upsert_bookmark_delta(
                source_profile_id=profile_id,
                browser_guid=item.synthetic_guid,
                url=item.url,
                title=item.title,
                folder_path=item.folder_path,
                browser_created_at=item.browser_created_at,
            )
        except ValueError:
            skipped += 1
            continue

        if res.created_bookmark:
            created += 1
        else:
            existing += 1

    return HtmlImportSummary(
        profile_id=profile_id,
        total_parsed=len(parsed),
        created_bookmarks=created,
        existing_bookmarks=existing,
        skipped_invalid=skipped,
    )
