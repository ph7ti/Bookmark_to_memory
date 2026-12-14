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
from bookmark_memory.catalog.curation import (
    export_bookmark_markdown,
    import_human_note_from_markdown,
    inspect_bookmark,
)
from bookmark_memory.catalog.search import SearchFilters, reindex_fts, search_bookmarks
from bookmark_memory.catalog.topics import (
    assign_topic,
    create_or_get_topic,
    list_topics,
    unassign_topic,
)
from bookmark_memory.domain.contracts import (
    RelatorioExecucao,
    RoteiroSpec,
    export_json_schemas,
    load_structured_file,
)
from bookmark_memory.domain.enums import CaptureStatus, PrivacyClass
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
topic_app = typer.Typer(help="Gestão de tópicos curados e atribuições a favoritos.")
app.add_typer(schemas_app, name="schemas")
app.add_typer(topic_app, name="topic")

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


@app.command("search")
def cmd_search(
    query: Annotated[str | None, typer.Argument()] = None,
    topic: Annotated[str | None, typer.Option("--topic")] = None,
    tech: Annotated[str | None, typer.Option("--tech")] = None,
    privacy: Annotated[PrivacyClass | None, typer.Option("--privacy")] = None,
    status: Annotated[CaptureStatus | None, typer.Option("--status")] = None,
    only_relevant: Annotated[bool, typer.Option("--only-relevant")] = False,
    min_confidence: Annotated[int | None, typer.Option("--min-confidence")] = None,
    include_mirrors: Annotated[bool, typer.Option("--include-mirrors")] = False,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Consulta a memória operacional com FTS5 (BM25) e filtros estruturados."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    hits = search_bookmarks(
        repo,
        SearchFilters(
            query=query,
            topic=topic,
            tech=tech,
            privacy_class=privacy,
            capture_status=status,
            only_relevant=only_relevant,
            min_confidence=min_confidence,
            deduplicate_groups=not include_mirrors,
            limit=limit,
        ),
    )
    if not hits:
        console.print("[yellow]Nenhum resultado encontrado.[/yellow]")
        return

    table = Table(title=f"Resultados ({len(hits)})")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Título / URL")
    table.add_column("Priv.", style="magenta")
    table.add_column("Status")
    table.add_column("Tópicos")
    table.add_column("Trecho")
    for hit in hits:
        title_cell = f"{hit.title}\n[dim]{hit.normalized_url}[/dim]"
        if hit.mirror_count:
            title_cell += f" [dim](+{hit.mirror_count} espelhos)[/dim]"
        table.add_row(
            hit.bookmark_id,
            title_cell,
            hit.privacy_class.value,
            hit.capture_status.value,
            ", ".join(hit.topics) or "-",
            hit.snippet[:120],
        )
    console.print(table)


@app.command("show")
def cmd_show(
    bookmark_id: Annotated[str, typer.Argument()],
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Exibe o dossiê completo de um favorito (fontes, snapshots, tópicos e avaliação)."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        dossier = inspect_bookmark(repo, bookmark_id)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(f"[bold cyan]{dossier.bookmark_id}[/bold cyan] — {dossier.normalized_url}")
    console.print(
        f"  Privacidade: {dossier.privacy_class.value} | "
        f"Captura: {dossier.capture_status.value} | "
        f"Snapshots: {len(dossier.snapshots)} | "
        f"Sínteses: {dossier.synthesis_count}"
    )
    if dossier.topics:
        console.print("  Tópicos:     " + ", ".join(t["slug"] for t in dossier.topics))
    if dossier.user_evaluation:
        ev = dossier.user_evaluation
        console.print(
            f"  Avaliação:   confiança={ev['confidence_level']} "
            f"relevante={bool(ev['still_relevant'])} origem={ev['source_origin']}"
        )
        if ev["why_saved"]:
            console.print(f"  Por quê:     {ev['why_saved']}")
    if dossier.mirrors:
        console.print(
            f"  Espelhos:    {len(dossier.mirrors)} no grupo {dossier.duplicate_group_id}"
        )


@topic_app.command("create")
def cmd_topic_create(
    name: Annotated[str, typer.Argument()],
    description: Annotated[str, typer.Option("--description")] = "",
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Cria (ou obtém) um tópico curado por humano."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    topic = create_or_get_topic(repo, name=name, description=description, curated_by_human=True)
    console.print(f"[green]Tópico pronto:[/green] {topic.slug} ({topic.name})")


@topic_app.command("list")
def cmd_topic_list(
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Lista todos os tópicos cadastrados e suas contagens."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    topics = list_topics(repo)
    if not topics:
        console.print("[yellow]Nenhum tópico cadastrado.[/yellow]")
        return
    table = Table(title="Tópicos")
    table.add_column("Slug", style="cyan")
    table.add_column("Nome")
    table.add_column("Curado")
    table.add_column("Favoritos", justify="right")
    for t in topics:
        table.add_row(
            t.slug, t.name, "humano" if t.curated_by_human else "ia", str(t.bookmark_count)
        )
    console.print(table)


@topic_app.command("assign")
def cmd_topic_assign(
    bookmark_id: Annotated[str, typer.Argument()],
    topic_slug: Annotated[str, typer.Argument()],
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Associa manualmente um tópico a um favorito."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        assign_topic(repo, bookmark_id=bookmark_id, topic_slug=topic_slug, assigned_by="human")
    except (KeyError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Tópico {topic_slug!r} associado a {bookmark_id}.[/green]")


@topic_app.command("unassign")
def cmd_topic_unassign(
    bookmark_id: Annotated[str, typer.Argument()],
    topic_slug: Annotated[str, typer.Argument()],
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Remove associação de um tópico a um favorito."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    removed = unassign_topic(repo, bookmark_id=bookmark_id, topic_slug=topic_slug)
    if removed:
        console.print(f"[green]Tópico {topic_slug!r} removido de {bookmark_id}.[/green]")
    else:
        console.print("[yellow]Associação não encontrada.[/yellow]")


@app.command("evaluate")
def cmd_evaluate(
    bookmark_id: Annotated[str, typer.Argument()],
    why: Annotated[str, typer.Option("--why", help="Por que este favorito foi salvo.")],
    confidence: Annotated[int | None, typer.Option("--confidence", min=1, max=5)] = None,
    relevant: Annotated[bool, typer.Option("--relevant/--obsolete")] = True,
    notes: Annotated[str, typer.Option("--notes")] = "",
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Registra avaliação humana soberana para um favorito (nunca sobrescrita por IA)."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    repo.save_user_evaluation(
        bookmark_id=bookmark_id,
        why_saved=why,
        confidence_level=confidence,
        still_relevant=relevant,
        personal_notes=notes,
        source_origin="cli",
    )
    console.print(f"[green]Avaliação humana salva para {bookmark_id}.[/green]")


@app.command("export-md")
def cmd_export_md(
    bookmark_id: Annotated[str, typer.Argument()],
    out_dir: Annotated[Path, typer.Option("--out-dir")] = Path("exports/markdown"),
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Exporta espelho Markdown de uma via (compatível com Obsidian) para um favorito."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        path = export_bookmark_markdown(repo, bookmark_id, out_dir)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Espelho Markdown gerado em:[/green] {path}")


@app.command("import-note")
def cmd_import_note(
    file_path: Annotated[Path, typer.Argument(exists=True, readable=True)],
    bookmark_id: Annotated[str | None, typer.Option("--bookmark-id")] = None,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Importa explicitamente edição humana de um arquivo Markdown/Obsidian para a base."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        res = import_human_note_from_markdown(repo, file_path, bookmark_id=bookmark_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Nota humana importada para {res.bookmark_id}[/green]")
    console.print(f"  Origem registrada: {res.source_origin}")


@app.command("reindex-fts")
def cmd_reindex_fts(
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Reconstrói o índice FTS5 a partir das extrações salvas no SQLite."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    count = reindex_fts(repo)
    console.print(f"[green]Índice FTS5 reconstruído com {count} extrações.[/green]")


if __name__ == "__main__":
    app()
