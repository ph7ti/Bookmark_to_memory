"""Consulta, revisão humana e publicação de novas versões de roteiros (PROJECT.md §14)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from bookmark_memory.domain.contracts import RoteiroSpec, load_structured_file
from bookmark_memory.domain.enums import PrivacyClass, RoteiroUseCase, TrustState
from bookmark_memory.storage.repository import FoundationRepository


@dataclass(frozen=True, slots=True)
class RoteiroSummary:
    roteiro_id: str
    title: str
    use_case: RoteiroUseCase
    privacy_class: PrivacyClass
    current_version: int
    trust_state: TrustState
    content_hash: str
    report_count: int
    updated_at: str


def list_roteiros(repo: FoundationRepository) -> list[RoteiroSummary]:
    """Lista todos os roteiros com estado de confiança da versão vigente e total de relatórios."""
    with repo.db.transaction() as conn:
        rows = conn.execute(
            """
            SELECT
                r.id, r.title, r.use_case, r.privacy_class, r.current_version, r.updated_at,
                rv.trust_state, rv.content_hash,
                (SELECT COUNT(*) FROM execution_reports er WHERE er.roteiro_id = r.id) AS rep_count
            FROM roteiros r
            JOIN roteiro_versions rv
                ON rv.roteiro_id = r.id AND rv.version = r.current_version
            ORDER BY r.updated_at DESC
            """
        ).fetchall()

    return [
        RoteiroSummary(
            roteiro_id=str(r["id"]),
            title=str(r["title"]),
            use_case=RoteiroUseCase(r["use_case"]),
            privacy_class=PrivacyClass(r["privacy_class"]),
            current_version=int(r["current_version"]),
            trust_state=TrustState(r["trust_state"]),
            content_hash=str(r["content_hash"]),
            report_count=int(r["rep_count"]),
            updated_at=str(r["updated_at"]),
        )
        for r in rows
    ]


def _resolve_version(repo: FoundationRepository, roteiro_id: str, version: int | None) -> int:
    if version is not None:
        return version
    with repo.db.transaction() as conn:
        row = conn.execute(
            "SELECT current_version FROM roteiros WHERE id = ?",
            (roteiro_id,),
        ).fetchone()
    if row is None:
        raise KeyError(f"Roteiro {roteiro_id!r} não encontrado.")
    return int(row["current_version"])


def get_roteiro_spec(
    repo: FoundationRepository,
    roteiro_id: str,
    *,
    version: int | None = None,
) -> tuple[RoteiroSpec, str]:
    """Carrega `RoteiroSpec` e `content_hash` de uma versão (ou da versão vigente)."""
    resolved = _resolve_version(repo, roteiro_id, version)
    row = repo.get_roteiro_version(roteiro_id, resolved)
    if row is None:
        raise KeyError(f"Roteiro {roteiro_id!r} v{resolved} não encontrado.")

    spec = RoteiroSpec.model_validate_json(row["spec_json"]).model_copy(
        update={"trust_state": TrustState(row["trust_state"])}
    )
    return spec, str(row["content_hash"])


def mark_roteiro_reviewed(
    repo: FoundationRepository,
    roteiro_id: str,
    *,
    version: int | None = None,
) -> tuple[int, TrustState]:
    """Promove um roteiro `sintetizado` para `revisado` após revisão humana."""
    resolved = _resolve_version(repo, roteiro_id, version)
    new_state = repo.transition_roteiro_trust_state(
        roteiro_id=roteiro_id,
        version=resolved,
        target_state=TrustState.REVISADO,
    )
    return resolved, new_state


def mark_roteiro_obsolete(
    repo: FoundationRepository,
    roteiro_id: str,
    *,
    version: int | None = None,
) -> tuple[int, TrustState]:
    """Marca uma versão de roteiro como `obsoleto`."""
    resolved = _resolve_version(repo, roteiro_id, version)
    new_state = repo.transition_roteiro_trust_state(
        roteiro_id=roteiro_id,
        version=resolved,
        target_state=TrustState.OBSOLETO,
    )
    return resolved, new_state


def publish_human_revision(
    repo: FoundationRepository,
    file_path: Path,
) -> tuple[str, int, str]:
    """Publica uma nova versão revisada por humano a partir de arquivo JSON ou YAML.

    A versão publicada nasce sempre como `revisado` (nunca herda `validado_em_execucao`).
    """
    raw = load_structured_file(file_path)
    # Remove eventual trust_state=validado_em_execucao do arquivo exportado antes de validar
    if raw.get("trust_state") == TrustState.VALIDADO_EM_EXECUCAO.value:
        raw["trust_state"] = TrustState.REVISADO.value

    spec = RoteiroSpec.model_validate(raw)

    with repo.db.transaction() as conn:
        row = conn.execute(
            "SELECT current_version FROM roteiros WHERE id = ?",
            (spec.roteiro_id,),
        ).fetchone()
    expected_next = int(row["current_version"]) + 1 if row else 1

    if spec.version != expected_next:
        spec = spec.model_copy(update={"version": expected_next})

    _, content_hash = repo.save_roteiro_version(spec, authored_by_human=True)
    return spec.roteiro_id, spec.version, content_hash
