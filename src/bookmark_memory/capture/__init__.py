"""Etapa 2 — Captura: importação HTML, coleta HTTP, extração via CAS e deduplicação."""

from bookmark_memory.capture.dedup import DeduplicationSummary, run_deduplication
from bookmark_memory.capture.extractor import (
    EXTRACTOR_VERSION,
    ExtractedContent,
    compute_simhash,
    extract_from_html,
    hamming_distance,
)
from bookmark_memory.capture.fetcher import FetchResult, SnapshotFetcher
from bookmark_memory.capture.html_import import (
    HtmlImportSummary,
    ParsedHtmlBookmark,
    import_bookmarks_html_file,
    parse_bookmarks_html,
)
from bookmark_memory.capture.pipeline import (
    CaptureBatchSummary,
    CapturePipeline,
    ExtractBatchSummary,
)
from bookmark_memory.capture.robots import DomainRateLimiter, RobotsPolicy

__all__ = [
    "CaptureBatchSummary",
    "CapturePipeline",
    "DeduplicationSummary",
    "DomainRateLimiter",
    "EXTRACTOR_VERSION",
    "ExtractBatchSummary",
    "ExtractedContent",
    "FetchResult",
    "HtmlImportSummary",
    "ParsedHtmlBookmark",
    "RobotsPolicy",
    "SnapshotFetcher",
    "compute_simhash",
    "extract_from_html",
    "hamming_distance",
    "import_bookmarks_html_file",
    "parse_bookmarks_html",
    "run_deduplication",
]
