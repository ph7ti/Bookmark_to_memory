"""Etapa 3 — Catálogo e busca: FTS5 BM25, tópicos curados, dossiê e curadoria humana."""

from bookmark_memory.catalog.curation import (
    BookmarkDossier,
    ImportedNoteResult,
    export_bookmark_markdown,
    import_human_note_from_markdown,
    inspect_bookmark,
    render_bookmark_markdown,
)
from bookmark_memory.catalog.search import (
    SearchFilters,
    SearchHit,
    reindex_fts,
    rrf_fuse,
    sanitize_fts_query,
    search_bookmarks,
)
from bookmark_memory.catalog.topics import (
    TopicInfo,
    assign_topic,
    create_or_get_topic,
    list_topics,
    slugify,
    suggest_topics_from_metadata,
    unassign_topic,
)

__all__ = [
    "BookmarkDossier",
    "ImportedNoteResult",
    "SearchFilters",
    "SearchHit",
    "TopicInfo",
    "assign_topic",
    "create_or_get_topic",
    "export_bookmark_markdown",
    "import_human_note_from_markdown",
    "inspect_bookmark",
    "list_topics",
    "reindex_fts",
    "render_bookmark_markdown",
    "rrf_fuse",
    "sanitize_fts_query",
    "search_bookmarks",
    "slugify",
    "suggest_topics_from_metadata",
    "unassign_topic",
]
