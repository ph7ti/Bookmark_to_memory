"""Etapa 6 — Retorno: ingestão de relatórios externos e feedback operacional."""

from bookmark_memory.reports.service import (
    ExecutionReportRecord,
    ReportAlreadyExistsError,
    RoteiroFeedbackSummary,
    ingest_report_file,
    list_execution_reports,
    render_feedback_markdown,
    summarize_roteiro_feedback,
)

__all__ = [
    "ExecutionReportRecord",
    "ReportAlreadyExistsError",
    "RoteiroFeedbackSummary",
    "ingest_report_file",
    "list_execution_reports",
    "render_feedback_markdown",
    "summarize_roteiro_feedback",
]
