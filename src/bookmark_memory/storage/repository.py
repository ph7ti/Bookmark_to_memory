"""Repositório de fundação garantindo as invariantes de PROJECT.md sobre SQLite + CAS."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from bookmark_memory.domain.contracts import (
    Provenance,
    RelatorioExecucao,
    RoteiroSpec,
)
from bookmark_memory.domain.enums import (
    CaptureMethod,
    CaptureStatus,
    PrivacyClass,
    SynthesisTargetType,
    TrustState,
)
from bookmark_memory.domain.privacy import classify_url_privacy
from bookmark_memory.domain.trust import (
    TrustTransitionError,
    evaluate_execution_promotion,
    initial_state_for_new_roteiro_version,
    validate_manual_trust_transition,
)
from bookmark_memory.domain.url_norm import normalize_url
from bookmark_memory.storage.cas import ContentAddressedStore
from bookmark_memory.storage.database import Database


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


@dataclass(frozen=True, slots=True)
class BookmarkUpsertResult:
    bookmark_id: str
    source_ref_id: str
    created_bookmark: bool
    normalized_url: str
    privacy_class: PrivacyClass
    capture_status: CaptureStatus


@dataclass(frozen=True, slots=True)
class SnapshotRecordResult:
    snapshot_id: str
    content_sha256: str
    byte_size: int
    deduplicated_blob: bool
    cas_relative_path: str


@dataclass(frozen=True, slots=True)
class ReportIngestionResult:
    report_id: str
    hash_matched: bool
    promoted: bool
    resulting_trust_state: TrustState
    reason: str


class FoundationRepository:
    """Operações transacionais da Etapa 1 (Fundação)."""

    def __init__(self, db: Database, cas: ContentAddressedStore) -> None:
        self.db = db
        self.cas = cas

    # ------------------------------------------------------------------
    # Perfis de navegador e favoritos (deltas idempotentes)
    # ------------------------------------------------------------------
    def register_source_profile(
        self,
        *,
        profile_id: str,
        kind: str,
        label: str,
        machine_id: str | None = None,
    ) -> str:
        now = _now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO source_profiles (id, kind, label, machine_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    label = excluded.label,
                    machine_id = COALESCE(excluded.machine_id, source_profiles.machine_id)
                """,
                (profile_id, kind, label, machine_id, now),
            )
        return profile_id

    def upsert_bookmark_delta(
        self,
        *,
        source_profile_id: str,
        browser_guid: str,
        url: str,
        title: str,
        folder_path: str = "",
        browser_created_at: str | None = None,
        privacy_override: PrivacyClass | None = None,
    ) -> BookmarkUpsertResult:
        """Ingere delta idempotente de favorito.

        Dois navegadores com GUIDs diferentes apontando para a mesma URL normalizada
        convergem para um único registro em `bookmarks` e mantêm duas linhas em
        `bookmark_source_refs` (PROJECT.md §8, §18).
        """
        norm = normalize_url(url)
        decision = classify_url_privacy(url)
        privacy_class = privacy_override or decision.privacy_class
        now = _now_iso()

        with self.db.transaction() as conn:
            existing = conn.execute(
                """
                SELECT id, privacy_class, capture_status
                FROM bookmarks
                WHERE canonical_key = ?
                """,
                (norm.canonical_key,),
            ).fetchone()

            if existing is None:
                bookmark_id = _new_id("bm")
                conn.execute(
                    """
                    INSERT INTO bookmarks (
                        id, normalized_url, canonical_key, original_url,
                        privacy_class, capture_status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bookmark_id,
                        norm.normalized_url,
                        norm.canonical_key,
                        url,
                        privacy_class.value,
                        decision.initial_capture_status.value,
                        now,
                        now,
                    ),
                )
                created_bookmark = True
                effective_privacy = privacy_class
                effective_status = decision.initial_capture_status
            else:
                bookmark_id = str(existing["id"])
                created_bookmark = False
                effective_privacy = PrivacyClass(existing["privacy_class"])
                effective_status = CaptureStatus(existing["capture_status"])
                conn.execute(
                    "UPDATE bookmarks SET updated_at = ? WHERE id = ?",
                    (now, bookmark_id),
                )

            ref_row = conn.execute(
                """
                SELECT id FROM bookmark_source_refs
                WHERE source_profile_id = ? AND browser_guid = ?
                """,
                (source_profile_id, browser_guid),
            ).fetchone()

            if ref_row is None:
                source_ref_id = _new_id("ref")
                conn.execute(
                    """
                    INSERT INTO bookmark_source_refs (
                        id, bookmark_id, source_profile_id, browser_guid,
                        title, folder_path, browser_created_at, last_seen_at, removed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
                    """,
                    (
                        source_ref_id,
                        bookmark_id,
                        source_profile_id,
                        browser_guid,
                        title,
                        folder_path,
                        browser_created_at,
                        now,
                    ),
                )
            else:
                source_ref_id = str(ref_row["id"])
                conn.execute(
                    """
                    UPDATE bookmark_source_refs
                    SET bookmark_id = ?, title = ?, folder_path = ?,
                        last_seen_at = ?, removed_at = NULL
                    WHERE id = ?
                    """,
                    (bookmark_id, title, folder_path, now, source_ref_id),
                )

        return BookmarkUpsertResult(
            bookmark_id=bookmark_id,
            source_ref_id=source_ref_id,
            created_bookmark=created_bookmark,
            normalized_url=norm.normalized_url,
            privacy_class=effective_privacy,
            capture_status=effective_status,
        )

    # ------------------------------------------------------------------
    # Avaliação humana soberana (PROJECT.md §8, §16)
    # ------------------------------------------------------------------
    def save_user_evaluation(
        self,
        *,
        bookmark_id: str,
        why_saved: str,
        confidence_level: int | None = None,
        still_relevant: bool = True,
        personal_notes: str = "",
        source_origin: str = "cli",
    ) -> None:
        if not source_origin.strip():
            raise ValueError("source_origin é obrigatório para rastrear origem de dado humano.")
        now = _now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO user_evaluations (
                    bookmark_id, why_saved, confidence_level, still_relevant,
                    personal_notes, source_origin, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bookmark_id) DO UPDATE SET
                    why_saved = excluded.why_saved,
                    confidence_level = excluded.confidence_level,
                    still_relevant = excluded.still_relevant,
                    personal_notes = excluded.personal_notes,
                    source_origin = excluded.source_origin,
                    updated_at = excluded.updated_at
                """,
                (
                    bookmark_id,
                    why_saved,
                    confidence_level,
                    1 if still_relevant else 0,
                    personal_notes,
                    source_origin,
                    now,
                ),
            )

    def get_user_evaluation(self, bookmark_id: str) -> dict[str, Any] | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM user_evaluations WHERE bookmark_id = ?",
                (bookmark_id,),
            ).fetchone()
            return dict(row) if row else None

    # ------------------------------------------------------------------
    # Snapshots imutáveis (CAS + metadados SQLite)
    # ------------------------------------------------------------------
    def record_snapshot(
        self,
        *,
        bookmark_id: str,
        raw_content: bytes,
        content_type: str,
        final_url: str,
        capture_method: CaptureMethod = CaptureMethod.HTTP_GET,
        http_status: int | None = 200,
        headers: dict[str, str] | None = None,
        page_published_at: str | None = None,
    ) -> SnapshotRecordResult:
        stored = self.cas.put(raw_content)
        snapshot_id = _new_id("snap")
        now = _now_iso()
        headers_json = json.dumps(headers or {}, sort_keys=True, ensure_ascii=False)

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO snapshots (
                    id, bookmark_id, content_sha256, content_type, byte_size,
                    compressed_size, compression, cas_relative_path, final_url,
                    http_status, headers_json, capture_method, page_published_at, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot_id,
                    bookmark_id,
                    stored.sha256,
                    content_type,
                    stored.byte_size,
                    stored.compressed_size,
                    stored.compression,
                    stored.relative_path,
                    final_url,
                    http_status,
                    headers_json,
                    capture_method.value,
                    page_published_at,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE bookmarks
                SET capture_status = ?, updated_at = ?
                WHERE id = ?
                """,
                (CaptureStatus.CAPTURADO.value, now, bookmark_id),
            )

        return SnapshotRecordResult(
            snapshot_id=snapshot_id,
            content_sha256=stored.sha256,
            byte_size=stored.byte_size,
            deduplicated_blob=stored.deduplicated,
            cas_relative_path=stored.relative_path,
        )

    # ------------------------------------------------------------------
    # Proveniência e sínteses versionadas (PROJECT.md §13)
    # ------------------------------------------------------------------
    def _insert_provenance(self, conn: Any, provenance: Provenance) -> str:
        prov_id = _new_id("prov")
        conn.execute(
            """
            INSERT INTO provenance_records (
                id, provider, provider_tier, model, quantization,
                prompt_version, temperature, source_hashes_json,
                privacy_override_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                prov_id,
                provenance.provider,
                provenance.provider_tier.value,
                provenance.model,
                provenance.quantization,
                provenance.prompt_version,
                provenance.temperature,
                json.dumps(provenance.source_hashes, ensure_ascii=False),
                provenance.privacy_override.model_dump_json()
                if provenance.privacy_override
                else None,
                provenance.created_at.isoformat(),
            ),
        )
        return prov_id

    def record_synthesis_version(
        self,
        *,
        target_type: SynthesisTargetType,
        target_id: str,
        summary_md: str,
        provenance: Provenance,
        relations: list[dict[str, Any]] | None = None,
        citations: list[dict[str, Any]] | None = None,
    ) -> tuple[str, int]:
        """Cria nova versão imutável de síntese preservando versões anteriores."""
        now = _now_iso()
        with self.db.transaction() as conn:
            prov_id = self._insert_provenance(conn, provenance)
            row = conn.execute(
                """
                SELECT COALESCE(MAX(version), 0) AS max_v
                FROM syntheses
                WHERE target_type = ? AND target_id = ?
                """,
                (target_type.value, target_id),
            ).fetchone()
            next_version = int(row["max_v"]) + 1
            synth_id = _new_id("syn")
            conn.execute(
                """
                INSERT INTO syntheses (
                    id, target_type, target_id, version, trust_state,
                    summary_md, relations_json, citations_json, provenance_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    synth_id,
                    target_type.value,
                    target_id,
                    next_version,
                    TrustState.SINTETIZADO.value,
                    summary_md,
                    json.dumps(relations or [], ensure_ascii=False),
                    json.dumps(citations or [], ensure_ascii=False),
                    prov_id,
                    now,
                ),
            )
        return synth_id, next_version

    def list_syntheses(
        self, target_type: SynthesisTargetType, target_id: str
    ) -> list[dict[str, Any]]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT s.*, p.provider, p.model, p.prompt_version, p.temperature
                FROM syntheses s
                JOIN provenance_records p ON p.id = s.provenance_id
                WHERE s.target_type = ? AND s.target_id = ?
                ORDER BY s.version ASC
                """,
                (target_type.value, target_id),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Roteiros versionados e relatórios de execução (PROJECT.md §14, §17)
    # ------------------------------------------------------------------
    def save_roteiro_version(
        self,
        spec: RoteiroSpec,
        *,
        authored_by_human: bool = False,
    ) -> tuple[str, str]:
        """Persiste uma nova versão imutável de roteiro.

        Regra crítica: nenhuma nova versão nasce em `validado_em_execucao`.
        Retorna `(roteiro_version_row_id, content_hash)`.
        """
        if spec.trust_state == TrustState.VALIDADO_EM_EXECUCAO:
            raise TrustTransitionError(
                "Uma versão de roteiro nunca pode ser criada diretamente "
                "como 'validado_em_execucao'."
            )

        enforced_state = initial_state_for_new_roteiro_version(authored_by_human=authored_by_human)
        normalized_spec = spec.model_copy(update={"trust_state": enforced_state})
        content_hash = normalized_spec.compute_content_hash()
        markdown_mirror = normalized_spec.to_markdown()
        now = _now_iso()
        version_row_id = _new_id("rv")

        with self.db.transaction() as conn:
            prov_id = (
                self._insert_provenance(conn, normalized_spec.provenance)
                if normalized_spec.provenance is not None
                else None
            )

            existing_roteiro = conn.execute(
                "SELECT current_version FROM roteiros WHERE id = ?",
                (normalized_spec.roteiro_id,),
            ).fetchone()

            if existing_roteiro is None:
                if normalized_spec.version != 1:
                    raise ValueError(
                        f"Primeira versão do roteiro {normalized_spec.roteiro_id!r} deve ser 1."
                    )
                conn.execute(
                    """
                    INSERT INTO roteiros (
                        id, title, use_case, privacy_class, current_version,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        normalized_spec.roteiro_id,
                        normalized_spec.title,
                        normalized_spec.use_case.value,
                        normalized_spec.privacy_class.value,
                        normalized_spec.version,
                        now,
                        now,
                    ),
                )
            else:
                expected_next = int(existing_roteiro["current_version"]) + 1
                if normalized_spec.version != expected_next:
                    raise ValueError(
                        f"Próxima versão esperada para {normalized_spec.roteiro_id!r} "
                        f"é {expected_next}, recebido {normalized_spec.version}."
                    )
                conn.execute(
                    """
                    UPDATE roteiros
                    SET title = ?, use_case = ?, privacy_class = ?,
                        current_version = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        normalized_spec.title,
                        normalized_spec.use_case.value,
                        normalized_spec.privacy_class.value,
                        normalized_spec.version,
                        now,
                        normalized_spec.roteiro_id,
                    ),
                )

            conn.execute(
                """
                INSERT INTO roteiro_versions (
                    id, roteiro_id, version, schema_version, content_hash,
                    trust_state, spec_json, markdown_mirror, provenance_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version_row_id,
                    normalized_spec.roteiro_id,
                    normalized_spec.version,
                    normalized_spec.schema_version,
                    content_hash,
                    enforced_state.value,
                    normalized_spec.model_dump_json(),
                    markdown_mirror,
                    prov_id,
                    now,
                    now,
                ),
            )

        return version_row_id, content_hash

    def transition_roteiro_trust_state(
        self,
        *,
        roteiro_id: str,
        version: int,
        target_state: TrustState,
    ) -> TrustState:
        """Executa transição manual de confiança, bloqueando promoção direta a validado."""
        now = _now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT id, trust_state, spec_json
                FROM roteiro_versions
                WHERE roteiro_id = ? AND version = ?
                """,
                (roteiro_id, version),
            ).fetchone()
            if row is None:
                raise KeyError(f"Roteiro {roteiro_id!r} v{version} não encontrado.")

            current = TrustState(row["trust_state"])
            new_state = validate_manual_trust_transition(current, target_state)

            spec = RoteiroSpec.model_validate_json(row["spec_json"]).model_copy(
                update={"trust_state": new_state}
            )
            conn.execute(
                """
                UPDATE roteiro_versions
                SET trust_state = ?, markdown_mirror = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_state.value, spec.to_markdown(), now, row["id"]),
            )
        return new_state

    def ingest_execution_report(self, report: RelatorioExecucao) -> ReportIngestionResult:
        """Anexa relatório externo e promove confiança SOMENTE se o hash bater com sucesso."""
        now = _now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT id, content_hash, trust_state, spec_json
                FROM roteiro_versions
                WHERE roteiro_id = ? AND version = ?
                """,
                (report.roteiro_id, report.roteiro_version),
            ).fetchone()
            if row is None:
                raise KeyError(
                    f"Roteiro {report.roteiro_id!r} v{report.roteiro_version} não existe na base."
                )

            current_state = TrustState(row["trust_state"])
            expected_hash = str(row["content_hash"])
            new_state, promoted, reason = evaluate_execution_promotion(
                current_state=current_state,
                expected_roteiro_id=report.roteiro_id,
                expected_version=report.roteiro_version,
                expected_hash=expected_hash,
                report_roteiro_id=report.roteiro_id,
                report_version=report.roteiro_version,
                report_hash=report.roteiro_hash,
                report_outcome=report.conclusao,
            )
            hash_matched = report.roteiro_hash == expected_hash

            conn.execute(
                """
                INSERT INTO execution_reports (
                    id, roteiro_id, roteiro_version, roteiro_hash, schema_version,
                    harness_name, harness_version, environment, conclusao,
                    hash_matched, promoted_trust, report_json, executed_at, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.report_id,
                    report.roteiro_id,
                    report.roteiro_version,
                    report.roteiro_hash,
                    report.schema_version,
                    report.harness_name,
                    report.harness_version,
                    report.environment,
                    report.conclusao.value,
                    1 if hash_matched else 0,
                    1 if promoted else 0,
                    report.model_dump_json(),
                    report.executed_at.isoformat(),
                    now,
                ),
            )

            if promoted:
                spec = RoteiroSpec.model_validate_json(row["spec_json"]).model_copy(
                    update={"trust_state": new_state}
                )
                conn.execute(
                    """
                    UPDATE roteiro_versions
                    SET trust_state = ?, markdown_mirror = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_state.value, spec.to_markdown(), now, row["id"]),
                )

        return ReportIngestionResult(
            report_id=report.report_id,
            hash_matched=hash_matched,
            promoted=promoted,
            resulting_trust_state=new_state,
            reason=reason,
        )

    def get_roteiro_version(self, roteiro_id: str, version: int) -> dict[str, Any] | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT * FROM roteiro_versions
                WHERE roteiro_id = ? AND version = ?
                """,
                (roteiro_id, version),
            ).fetchone()
            return dict(row) if row else None

    def get_stats(self) -> dict[str, int]:
        tables = (
            "source_profiles",
            "bookmarks",
            "bookmark_source_refs",
            "user_evaluations",
            "snapshots",
            "extractions",
            "syntheses",
            "roteiros",
            "roteiro_versions",
            "execution_reports",
        )
        stats: dict[str, int] = {}
        with self.db.transaction() as conn:
            for table in tables:
                row = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
                stats[table] = int(row["c"])
        return stats
