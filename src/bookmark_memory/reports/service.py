"""Ingestão de relatórios (`relatorio.v1`), auditoria e feedback (PROJECT.md §14, §17)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bookmark_memory.domain.contracts import RelatorioExecucao, load_structured_file
from bookmark_memory.domain.enums import ExecutionOutcome, TrustState
from bookmark_memory.storage.repository import FoundationRepository, ReportIngestionResult


class ReportAlreadyExistsError(ValueError):
    """Disparado quando um relatório com o mesmo `report_id` já foi ingerido (append-only)."""


@dataclass(frozen=True, slots=True)
class ExecutionReportRecord:
    report_id: str
    roteiro_id: str
    roteiro_version: int
    roteiro_hash: str
    harness_name: str
    harness_version: str | None
    environment: str
    conclusao: ExecutionOutcome
    hash_matched: bool
    promoted_trust: bool
    executed_at: str
    ingested_at: str
    deviations: list[str]
    corrections_applied: list[str]
    steps_executed: list[dict[str, Any]]
    notes: str | None


@dataclass(frozen=True, slots=True)
class RoteiroFeedbackSummary:
    roteiro_id: str
    version: int
    current_trust_state: TrustState
    content_hash: str
    total_reports: int
    matched_hash_reports: int
    mismatched_hash_reports: int
    success_count: int
    success_with_deviations_count: int
    failure_or_abort_count: int
    latest_outcome: ExecutionOutcome | None
    deviations: list[str]
    corrections_applied: list[str]
    needs_attention: bool
    attention_reasons: list[str]


def ingest_report_file(
    repo: FoundationRepository,
    file_path: Path,
) -> ReportIngestionResult:
    """Lê, valida (`relatorio.v1`) e ingere um relatório de execução JSON/YAML."""
    raw = load_structured_file(file_path)
    report = RelatorioExecucao.model_validate(raw)
    try:
        return repo.ingest_execution_report(report)
    except sqlite3.IntegrityError as exc:
        if "UNIQUE constraint failed: execution_reports.id" in str(exc):
            raise ReportAlreadyExistsError(
                f"Relatório {report.report_id!r} já foi ingerido anteriormente."
            ) from exc
        raise


def list_execution_reports(
    repo: FoundationRepository,
    *,
    roteiro_id: str | None = None,
    version: int | None = None,
) -> list[ExecutionReportRecord]:
    """Lista o histórico append-only de relatórios de execução."""
    clauses: list[str] = []
    params: list[object] = []
    if roteiro_id:
        clauses.append("roteiro_id = ?")
        params.append(roteiro_id)
    if version is not None:
        clauses.append("roteiro_version = ?")
        params.append(version)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with repo.db.transaction() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM execution_reports
            {where_sql}
            ORDER BY executed_at DESC, ingested_at DESC
            """,
            params,
        ).fetchall()

    records: list[ExecutionReportRecord] = []
    for row in rows:
        payload = json.loads(row["report_json"])
        records.append(
            ExecutionReportRecord(
                report_id=str(row["id"]),
                roteiro_id=str(row["roteiro_id"]),
                roteiro_version=int(row["roteiro_version"]),
                roteiro_hash=str(row["roteiro_hash"]),
                harness_name=str(row["harness_name"]),
                harness_version=row["harness_version"],
                environment=str(row["environment"]),
                conclusao=ExecutionOutcome(row["conclusao"]),
                hash_matched=bool(row["hash_matched"]),
                promoted_trust=bool(row["promoted_trust"]),
                executed_at=str(row["executed_at"]),
                ingested_at=str(row["ingested_at"]),
                deviations=list(payload.get("deviations") or []),
                corrections_applied=list(payload.get("corrections_applied") or []),
                steps_executed=list(payload.get("steps_executed") or []),
                notes=payload.get("notes"),
            )
        )
    return records


def summarize_roteiro_feedback(
    repo: FoundationRepository,
    roteiro_id: str,
    *,
    version: int | None = None,
) -> RoteiroFeedbackSummary:
    """Consolida o retorno operacional do harness para orientar revisões humanas futuras."""
    with repo.db.transaction() as conn:
        if version is None:
            r_row = conn.execute(
                "SELECT current_version FROM roteiros WHERE id = ?",
                (roteiro_id,),
            ).fetchone()
            if r_row is None:
                raise KeyError(f"Roteiro {roteiro_id!r} não encontrado.")
            resolved_version = int(r_row["current_version"])
        else:
            resolved_version = version

        rv = conn.execute(
            """
            SELECT trust_state, content_hash
            FROM roteiro_versions
            WHERE roteiro_id = ? AND version = ?
            """,
            (roteiro_id, resolved_version),
        ).fetchone()
        if rv is None:
            raise KeyError(f"Roteiro {roteiro_id!r} v{resolved_version} não encontrado.")

    reports = list_execution_reports(repo, roteiro_id=roteiro_id, version=resolved_version)
    matched = [r for r in reports if r.hash_matched]
    mismatched = [r for r in reports if not r.hash_matched]

    success_count = sum(1 for r in matched if r.conclusao == ExecutionOutcome.SUCESSO)
    dev_count = sum(1 for r in matched if r.conclusao == ExecutionOutcome.SUCESSO_COM_DESVIOS)
    fail_count = sum(
        1 for r in matched if r.conclusao in {ExecutionOutcome.FALHA, ExecutionOutcome.ABORTADO}
    )

    all_deviations: list[str] = []
    all_corrections: list[str] = []
    for rep in reports:
        for d in rep.deviations:
            if d not in all_deviations:
                all_deviations.append(d)
        for c in rep.corrections_applied:
            if c not in all_corrections:
                all_corrections.append(c)
        for step in rep.steps_executed:
            sd = step.get("deviation")
            if sd and sd not in all_deviations:
                all_deviations.append(str(sd))
            sc = step.get("correction_applied")
            if sc and sc not in all_corrections:
                all_corrections.append(str(sc))

    latest_outcome = matched[0].conclusao if matched else None
    attention_reasons: list[str] = []
    if mismatched:
        attention_reasons.append(
            f"{len(mismatched)} relatório(s) com hash divergente "
            "(harness executou versão diferente)."
        )
    if latest_outcome in {ExecutionOutcome.FALHA, ExecutionOutcome.ABORTADO}:
        attention_reasons.append(
            f"Última execução com hash correspondente encerrou em '{latest_outcome.value}'."
        )
    if all_deviations or all_corrections:
        attention_reasons.append(
            "Desvios ou correções em campo registrados; "
            "considere incorporar em nova versão do roteiro."
        )

    return RoteiroFeedbackSummary(
        roteiro_id=roteiro_id,
        version=resolved_version,
        current_trust_state=TrustState(rv["trust_state"]),
        content_hash=str(rv["content_hash"]),
        total_reports=len(reports),
        matched_hash_reports=len(matched),
        mismatched_hash_reports=len(mismatched),
        success_count=success_count,
        success_with_deviations_count=dev_count,
        failure_or_abort_count=fail_count,
        latest_outcome=latest_outcome,
        deviations=all_deviations,
        corrections_applied=all_corrections,
        needs_attention=bool(attention_reasons),
        attention_reasons=attention_reasons,
    )


def render_feedback_markdown(summary: RoteiroFeedbackSummary) -> str:
    """Renderiza relatório Markdown legível por humano do retorno operacional de um roteiro."""
    lines = [
        f"# Feedback Operacional — `{summary.roteiro_id}` v{summary.version}",
        "",
        f"- **Estado de confiança:** `{summary.current_trust_state.value}`",
        f"- **Content Hash:** `{summary.content_hash[:12]}`",
        f"- **Relatórios totais:** {summary.total_reports} "
        f"(hash exato: {summary.matched_hash_reports}, "
        f"divergente: {summary.mismatched_hash_reports})",
        f"- **Resultados (hash exato):** sucesso={summary.success_count}, "
        f"sucesso_com_desvios={summary.success_with_deviations_count}, "
        f"falha/abortado={summary.failure_or_abort_count}",
        "",
    ]
    if summary.attention_reasons:
        lines.append("## Pontos de atenção")
        lines.append("")
        for reason in summary.attention_reasons:
            lines.append(f"- {reason}")
        lines.append("")
    if summary.deviations:
        lines.append("## Desvios observados em execução")
        lines.append("")
        for dev in summary.deviations:
            lines.append(f"- {dev}")
        lines.append("")
    if summary.corrections_applied:
        lines.append("## Correções aplicadas em campo")
        lines.append("")
        for corr in summary.corrections_applied:
            lines.append(f"- {corr}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
