"""CLI local `b2m` — operações de fundação, validação de contratos e inspeção da base."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from bookmark_memory.capture.dedup import run_deduplication
from bookmark_memory.capture.html_import import import_bookmarks_html_file
from bookmark_memory.capture.pipeline import CapturePipeline
from bookmark_memory.domain.contracts import (
    RelatorioExecucao,
    RoteiroSpec,
    export_json_schemas,
    load_structured_file,
)
from bookmark_memory.domain.privacy import classify_url_privacy
from bookmark_memory.domain.url_norm import normalize_url
from bookmark_memory.storage.cas import ContentAddressedStore
from bookmark_memory.storage.database import Database
from bookmark_memory.storage.repository import FoundationRepository

DEFAULT_DATA_DIR = Path("data")

app = typer.Typer(
    name="b2m",
    help="Bookmark_to_memory — memória operacional pessoal a partir de favoritos.",
    no_args_is_help=True,
)
schemas_app = typer.Typer(help="Exportação e inspeção dos JSON Schemas versionados.")
app.add_typer(schemas_app, name="schemas")

console = Console()


def _open_repo(data_dir: Path) -> tuple[Database, ContentAddressedStore, FoundationRepository]:
    db = Database(data_dir / "memory.db")
    cas = ContentAddressedStore(data_dir / "cas")
    return db, cas, FoundationRepository(db, cas)


@app.command("init")
def cmd_init(
    data_dir: Annotated[
        Path,
        typer.Option(
            "--data-dir",
            help="Diretório local onde ficam o SQLite e o CAS de snapshots.",
        ),
    ] = DEFAULT_DATA_DIR,
) -> None:
    """Inicializa o banco SQLite, aplica migrações e prepara o CAS em disco."""
    db, cas, _ = _open_repo(data_dir)
    applied = db.migrate()
    version = db.current_schema_version()
    console.print(f"[green]Base inicializada em[/green] {data_dir.resolve()}")
    console.print(
        f"  SQLite: {db.db_path} (schema v{version}, migrações aplicadas agora: {applied})"
    )
    console.print(f"  CAS:    {cas.blobs_dir}")


@app.command("status")
def cmd_status(
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Exibe estado atual da base SQLite e contagens das entidades."""
    db, _, repo = _open_repo(data_dir)
    if not db.db_path.is_file():
        console.print(
            f"[yellow]Base não encontrada em {db.db_path}. Execute 'b2m init' primeiro.[/yellow]"
        )
        raise typer.Exit(code=1)

    version = db.current_schema_version()
    stats = repo.get_stats()

    table = Table(title=f"Bookmark_to_memory — Status (schema v{version})")
    table.add_column("Entidade", style="cyan")
    table.add_column("Total", justify="right", style="bold")
    for name, count in stats.items():
        table.add_row(name, str(count))
    console.print(table)


@schemas_app.command("export")
def cmd_schemas_export(
    out_dir: Annotated[
        Path,
        typer.Option(
            "--out-dir",
            help="Diretório de saída para os JSON Schemas versionados.",
        ),
    ] = Path("schemas"),
) -> None:
    """Exporta `roteiro.v1.schema.json` e `relatorio.v1.schema.json`."""
    roteiro_path, relatorio_path = export_json_schemas(out_dir)
    console.print("[green]Schemas exportados com sucesso:[/green]")
    console.print(f"  - {roteiro_path}")
    console.print(f"  - {relatorio_path}")


@app.command("validate-roteiro")
def cmd_validate_roteiro(
    file_path: Annotated[Path, typer.Argument(exists=True, readable=True)],
    markdown: Annotated[
        bool,
        typer.Option(
            "--markdown",
            help="Imprime o espelho Markdown gerado a partir do roteiro.",
        ),
    ] = False,
) -> None:
    """Valida um arquivo JSON/YAML de roteiro contra o contrato `roteiro.v1`."""
    try:
        data = load_structured_file(file_path)
        spec = RoteiroSpec.model_validate(data)
    except (ValueError, ValidationError) as exc:
        console.print(f"[red]Roteiro inválido:[/red]\n{exc}")
        raise typer.Exit(code=1) from exc

    content_hash = spec.compute_content_hash()
    console.print(f"[green]Roteiro válido[/green] ({spec.schema_version})")
    console.print(f"  ID:            {spec.roteiro_id} (v{spec.version})")
    console.print(f"  Caso de uso:   {spec.use_case.value}")
    console.print(f"  Confiança:     {spec.trust_state.value}")
    console.print(f"  Privacidade:   {spec.privacy_class.value}")
    console.print(f"  Content Hash:  {content_hash}")
    if markdown:
        console.print("\n" + spec.to_markdown())


@app.command("validate-report")
def cmd_validate_report(
    file_path: Annotated[Path, typer.Argument(exists=True, readable=True)],
) -> None:
    """Valida um arquivo JSON/YAML de relatório de execução contra `relatorio.v1`."""
    try:
        data = load_structured_file(file_path)
        report = RelatorioExecucao.model_validate(data)
    except (ValueError, ValidationError) as exc:
        console.print(f"[red]Relatório inválido:[/red]\n{exc}")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]Relatório válido[/green] ({report.schema_version})")
    console.print(f"  Report ID:     {report.report_id}")
    console.print(f"  Roteiro alvo:  {report.roteiro_id} (v{report.roteiro_version})")
    console.print(f"  Roteiro Hash:  {report.roteiro_hash}")
    console.print(f"  Harness:       {report.harness_name} @ {report.environment}")
    console.print(f"  Conclusão:     {report.conclusao.value}")


@app.command("classify-url")
def cmd_classify_url(url: Annotated[str, typer.Argument()]) -> None:
    """Normaliza uma URL e exibe sua classificação determinística de privacidade."""
    norm = normalize_url(url)
    decision = classify_url_privacy(url)
    console.print(f"Original:     {norm.original_url}")
    console.print(f"Normalizada:  {norm.normalized_url}")
    console.print(f"CanonicalKey: {norm.canonical_key}")
    console.print(f"Privacidade:  {decision.privacy_class.value}")
    console.print(
        f"Capturável:   {decision.is_capturable} ({decision.initial_capture_status.value})"
    )
    console.print(f"Motivo:       {decision.reason}")


@app.command("import-html")
def cmd_import_html(
    file_path: Annotated[Path, typer.Argument(exists=True, readable=True)],
    profile_id: Annotated[str, typer.Option("--profile-id")] = "html-import-default",
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Importa favoritos de um arquivo HTML (Netscape Bookmark) de forma idempotente."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    summary = import_bookmarks_html_file(repo, file_path, profile_id=profile_id)
    console.print(f"[green]Importação concluída[/green] (perfil: {summary.profile_id})")
    console.print(f"  Lidos:       {summary.total_parsed}")
    console.print(f"  Novos:       {summary.created_bookmarks}")
    console.print(f"  Já na base:  {summary.existing_bookmarks}")
    console.print(f"  Ignorados:   {summary.skipped_invalid}")


@app.command("capture")
def cmd_capture(
    max_items: Annotated[int | None, typer.Option("--max-items")] = None,
    bookmark_id: Annotated[str | None, typer.Option("--bookmark-id")] = None,
    retry_temp: Annotated[
        bool,
        typer.Option("--retry-temp", help="Inclui itens em estado 'erro_temporario'."),
    ] = False,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Captura snapshots imutáveis para favoritos pendentes respeitando robots.txt."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    pipeline = CapturePipeline(repo)
    summary = pipeline.capture_pending(
        max_items=max_items,
        bookmark_id=bookmark_id,
        include_retryable=retry_temp,
    )
    console.print(f"[green]Captura concluída[/green] (job: {summary.job_id})")
    console.print(f"  Processados: {summary.processed}")
    console.print(f"  Capturados:  {summary.captured}")
    if summary.status_counts:
        for st, count in sorted(summary.status_counts.items()):
            console.print(f"    - {st}: {count}")


@app.command("extract")
def cmd_extract(
    max_items: Annotated[int | None, typer.Option("--max-items")] = None,
    bookmark_id: Annotated[str | None, typer.Option("--bookmark-id")] = None,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Extrai texto limpo, metadados, SimHash e FTS5 a partir dos snapshots no CAS."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    pipeline = CapturePipeline(repo)
    summary = pipeline.extract_pending(bookmark_id=bookmark_id, max_items=max_items)
    console.print("[green]Extração concluída[/green]")
    console.print(f"  Snapshots processados: {summary.processed}")
    console.print(f"  Extrações gravadas:    {summary.extracted}")


@app.command("deduplicate")
def cmd_deduplicate(
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Agrupa favoritos duplicados por link canônico, hash exato de texto e SimHash."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    summary = run_deduplication(repo)
    console.print("[green]Deduplicação concluída[/green]")
    console.print(f"  Grupos criados:         {summary.groups_created}")
    console.print(f"  Favoritos agrupados:    {summary.bookmarks_grouped}")
    console.print(f"  Matches canônicos:      {summary.canonical_matches}")
    console.print(f"  Matches texto exato:    {summary.exact_text_matches}")
    console.print(f"  Matches SimHash:        {summary.simhash_matches}")


if __name__ == "__main__":
    app()
