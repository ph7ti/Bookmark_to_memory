"""Camada de persistência: SQLite (dono da base) + CAS imutável em disco."""

from bookmark_memory.storage.cas import ContentAddressedStore, SnapshotIntegrityError, StoredBlob
from bookmark_memory.storage.database import Database
from bookmark_memory.storage.repository import (
    BookmarkUpsertResult,
    FoundationRepository,
    ReportIngestionResult,
    SnapshotRecordResult,
)

__all__ = [
    "BookmarkUpsertResult",
    "ContentAddressedStore",
    "Database",
    "FoundationRepository",
    "ReportIngestionResult",
    "SnapshotIntegrityError",
    "SnapshotRecordResult",
    "StoredBlob",
]
