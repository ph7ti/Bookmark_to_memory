"""Orquestrador da Etapa 2: fila de captura idempotente e extração via CAS."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from bookmark_memory.capture.extractor import EXTRACTOR_VERSION, extract_from_html
from bookmark_memory.capture.fetcher import SnapshotFetcher
from bookmark_memory.domain.enums import CaptureStatus, JobStatus, PrivacyClass
from bookmark_memory.storage.repository import FoundationRepository


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class CaptureBatchSummary:
    job_id: str
    processed: int
    captured: int
    status_counts: dict[str, int]


@dataclass(frozen=True, slots=True)
class ExtractBatchSummary:
    processed: int
    extracted: int
    skipped: int


class CapturePipeline:
    """Executa estágios 3 (captura de snapshot) e 4 (extração a partir do snapshot)."""

    def __init__(self, repo: FoundationRepository, fetcher: SnapshotFetcher | None = None) -> None:
        self.repo = repo
        self.fetcher = fetcher

    def capture_pending(
        self,
        *,
        max_items: int | None = None,
        bookmark_id: str | None = None,
        include_retryable: bool = False,
    ) -> CaptureBatchSummary:
        """Captura favoritos pendentes (ou um favorito específico) registrando job e estados."""
        statuses = [CaptureStatus.PENDENTE.value]
        if include_retryable:
            statuses.append(CaptureStatus.ERRO_TEMPORARIO.value)

        with self.repo.db.transaction() as conn:
            if bookmark_id:
                rows = conn.execute(
                    "SELECT id, normalized_url, privacy_class FROM bookmarks WHERE id = ?",
                    (bookmark_id,),
                ).fetchall()
            else:
                placeholders = ",".join("?" for _ in statuses)
                limit_clause = f"LIMIT {int(max_items)}" if max_items is not None else ""
                rows = conn.execute(
                    f"""
                    SELECT id, normalized_url, privacy_class
                    FROM bookmarks
                    WHERE capture_status IN ({placeholders})
                    ORDER BY created_at ASC
                    {limit_clause}
                    """,
                    statuses,
                ).fetchall()

            job_id = f"job_{uuid.uuid4().hex[:16]}"
            now = _now_iso()
            conn.execute(
                """
                INSERT INTO processing_jobs (
                    id, stage, status, max_items, processed_items, created_at, updated_at
                ) VALUES (?, 'capture', ?, ?, 0, ?, ?)
                """,
                (job_id, JobStatus.EM_EXECUCAO.value, max_items, now, now),
            )

        targets = [dict(r) for r in rows]
        status_counts: dict[str, int] = {}
        captured = 0
        processed = 0

        owns_fetcher = self.fetcher is None
        fetcher = self.fetcher or SnapshotFetcher()
        try:
            for item in targets:
                bm_id = str(item["id"])
                url = str(item["normalized_url"])
                privacy = PrivacyClass(item["privacy_class"])

                result = fetcher.fetch(url, privacy_class=privacy)
                processed += 1
                status_counts[result.status.value] = status_counts.get(result.status.value, 0) + 1

                if result.status == CaptureStatus.CAPTURADO and result.raw_content is not None:
                    self.repo.record_snapshot(
                        bookmark_id=bm_id,
                        raw_content=result.raw_content,
                        content_type=result.content_type,
                        final_url=result.final_url,
                        capture_method=result.capture_method,
                        http_status=result.http_status,
                        headers=result.headers,
                    )
                    captured += 1
                else:
                    # Registra explicitamente o estado de inacessibilidade (PROJECT.md §10, §18)
                    with self.repo.db.transaction() as conn:
                        conn.execute(
                            """
                            UPDATE bookmarks
                            SET capture_status = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            (result.status.value, _now_iso(), bm_id),
                        )

                with self.repo.db.transaction() as conn:
                    conn.execute(
                        """
                        UPDATE processing_jobs
                        SET processed_items = ?, cursor_json = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (processed, json.dumps({"last_bookmark_id": bm_id}), _now_iso(), job_id),
                    )

            with self.repo.db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE processing_jobs
                    SET status = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (JobStatus.CONCLUIDO.value, _now_iso(), job_id),
                )
        finally:
            if owns_fetcher:
                fetcher.close()

        return CaptureBatchSummary(
            job_id=job_id,
            processed=processed,
            captured=captured,
            status_counts=status_counts,
        )

    def extract_pending(
        self,
        *,
        bookmark_id: str | None = None,
        max_items: int | None = None,
    ) -> ExtractBatchSummary:
        """Extrai texto e metadados exclusivamente de snapshots já gravados no CAS."""
        with self.repo.db.transaction() as conn:
            params: list[object] = [EXTRACTOR_VERSION]
            where_bm = ""
            if bookmark_id:
                where_bm = "AND s.bookmark_id = ?"
                params.append(bookmark_id)

            limit_clause = f"LIMIT {int(max_items)}" if max_items is not None else ""
            rows = conn.execute(
                f"""
                SELECT s.id AS snapshot_id, s.bookmark_id, s.content_sha256, s.final_url
                FROM snapshots s
                LEFT JOIN extractions e
                    ON e.snapshot_id = s.id AND e.extractor_version = ?
                WHERE e.id IS NULL {where_bm}
                ORDER BY s.captured_at ASC
                {limit_clause}
                """,
                params,
            ).fetchall()

        processed = 0
        extracted = 0
        skipped = 0

        for row in rows:
            processed += 1
            snap_id = str(row["snapshot_id"])
            bm_id = str(row["bookmark_id"])
            sha256 = str(row["content_sha256"])
            final_url = str(row["final_url"])

            raw_bytes = self.repo.cas.get(sha256)
            data = extract_from_html(raw_bytes, source_url=final_url)

            ext_id = f"ext_{uuid.uuid4().hex[:16]}"
            now = _now_iso()

            with self.repo.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO extractions (
                        id, snapshot_id, extractor_version, clean_text, text_sha256,
                        simhash, title, author, published_at, canonical_url,
                        alternate_urls_json, detected_tech_json, word_count, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ext_id,
                        snap_id,
                        data.extractor_version,
                        data.clean_text,
                        data.text_sha256,
                        data.simhash,
                        data.title,
                        data.author,
                        data.published_at,
                        data.canonical_url,
                        json.dumps(data.alternate_urls, ensure_ascii=False),
                        json.dumps(data.detected_tech, ensure_ascii=False),
                        data.word_count,
                        now,
                    ),
                )
                # Alimenta o índice FTS5 para busca na Etapa 3
                conn.execute(
                    """
                    INSERT INTO extractions_fts (
                        extraction_id, bookmark_id, title, clean_text, detected_tech
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        ext_id,
                        bm_id,
                        data.title or "",
                        data.clean_text,
                        " ".join(data.detected_tech),
                    ),
                )
            extracted += 1

        return ExtractBatchSummary(processed=processed, extracted=extracted, skipped=skipped)
