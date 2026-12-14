"""Etapa 5 — Roteiros: geração ancorada em fontes, revisão humana e exportação para harness."""

from bookmark_memory.roteiros.exporter import ExportedRoteiroBundle, export_roteiro_bundle
from bookmark_memory.roteiros.generator import (
    ROTEIRO_PROMPT_VERSION,
    RoteiroGenerationResult,
    generate_roteiro_from_bookmarks,
)
from bookmark_memory.roteiros.review import (
    RoteiroSummary,
    get_roteiro_spec,
    list_roteiros,
    mark_roteiro_obsolete,
    mark_roteiro_reviewed,
    publish_human_revision,
)

__all__ = [
    "ExportedRoteiroBundle",
    "ROTEIRO_PROMPT_VERSION",
    "RoteiroGenerationResult",
    "RoteiroSummary",
    "export_roteiro_bundle",
    "generate_roteiro_from_bookmarks",
    "get_roteiro_spec",
    "list_roteiros",
    "mark_roteiro_obsolete",
    "mark_roteiro_reviewed",
    "publish_human_revision",
]
