"""CLI local `b2m` — operações de fundação, validação de contratos e inspeção da base."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from bookmark_memory.ai.benchmark import (
    evaluate_model_on_dataset,
    load_golden_dataset,
    render_benchmark_markdown,
)
from bookmark_memory.ai.catalog_triage import catalog_bookmark, catalog_pending_batch
from bookmark_memory.ai.config import (
    AIProfileConfig,
    ConfiguredAIRouter,
    load_routing_store,
    resolve_profile_for_task,
    set_task_routes,
    upsert_profile,
)
from bookmark_memory.ai.embeddings import hybrid_search_bookmarks, index_embeddings
from bookmark_memory.ai.providers import OpenAICompatibleProvider, ProviderConfig
from bookmark_memory.ai.router import AIRouter, BudgetGuard, TaskKind, simulate_batch_cost
from bookmark_memory.ai.synthesis import synthesize_bookmark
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
from bookmark_memory.domain.enums import (
    CaptureStatus,
    PrivacyClass,
    ProviderTier,
    RoteiroUseCase,
)
from bookmark_memory.domain.privacy import PrivacyPolicyViolation, classify_url_privacy
from bookmark_memory.domain.trust import TrustTransitionError
from bookmark_memory.domain.url_norm import normalize_url
from bookmark_memory.reports.service import (
    ReportAlreadyExistsError,
    ingest_report_file,
    list_execution_reports,
    render_feedback_markdown,
    summarize_roteiro_feedback,
)
from bookmark_memory.roteiros.exporter import export_roteiro_bundle
from bookmark_memory.roteiros.generator import generate_roteiro_from_bookmarks
from bookmark_memory.roteiros.review import (
    get_roteiro_spec,
    list_roteiros,
    mark_roteiro_obsolete,
    mark_roteiro_reviewed,
    publish_human_revision,
)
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
roteiro_app = typer.Typer(help="Geração, revisão humana e exportação de roteiros (`roteiro.v1`).")
report_app = typer.Typer(help="Ingestão e auditoria de relatórios externos (`relatorio.v1`).")
ai_app = typer.Typer(help="Perfis de modelos e roteamento por tarefa (catalog/synthesis/roteiro).")
app.add_typer(schemas_app, name="schemas")
app.add_typer(topic_app, name="topic")
app.add_typer(roteiro_app, name="roteiro")
app.add_typer(report_app, name="report")
app.add_typer(ai_app, name="ai")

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


@app.command("index-embeddings")
def cmd_index_embeddings(
    base_url: Annotated[str | None, typer.Option("--base-url")] = None,
    model: Annotated[str | None, typer.Option("--model")] = None,
    api_key_env: Annotated[str, typer.Option("--api-key-env")] = "B2M_AI_API_KEY",
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Indexa vetores de embedding (local offline por padrão ou endpoint OpenAI)."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    provider: OpenAICompatibleProvider | None = None
    if base_url and model:
        provider = OpenAICompatibleProvider(
            ProviderConfig(
                name="openai-compatible",
                tier=ProviderTier.LOCAL,
                base_url=base_url,
                model=model,
                api_key=os.environ.get(api_key_env, ""),
            )
        )
    try:
        count = index_embeddings(repo, provider=provider)
    finally:
        if provider is not None:
            provider.close()
    console.print(f"[green]Embeddings indexados:[/green] {count}")


@app.command("hybrid-search")
def cmd_hybrid_search(
    query: Annotated[str, typer.Argument()],
    topic: Annotated[str | None, typer.Option("--topic")] = None,
    tech: Annotated[str | None, typer.Option("--tech")] = None,
    privacy: Annotated[PrivacyClass | None, typer.Option("--privacy")] = None,
    limit: Annotated[int, typer.Option("--limit")] = 20,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Executa busca híbrida (FTS5 BM25 + similaridade vetorial via RRF)."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    hits = hybrid_search_bookmarks(
        repo,
        SearchFilters(
            query=query,
            topic=topic,
            tech=tech,
            privacy_class=privacy,
            limit=limit,
        ),
    )
    if not hits:
        console.print("[yellow]Nenhum resultado encontrado.[/yellow]")
        return

    table = Table(title=f"Busca Híbrida RRF ({len(hits)})")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Título / URL")
    table.add_column("Priv.", style="magenta")
    table.add_column("Tópicos")
    for hit in hits:
        table.add_row(
            hit.bookmark_id,
            f"{hit.title}\n[dim]{hit.normalized_url}[/dim]",
            hit.privacy_class.value,
            ", ".join(hit.topics) or "-",
        )
    console.print(table)


@ai_app.command("add-profile")
def cmd_ai_add_profile(
    profile_id: Annotated[str, typer.Argument(help="Identificador curto (ex.: local-fast).")],
    base_url: Annotated[str, typer.Option("--base-url")],
    model: Annotated[str, typer.Option("--model")],
    provider_name: Annotated[str, typer.Option("--provider")] = "llama.cpp",
    tier: Annotated[ProviderTier, typer.Option("--tier")] = ProviderTier.LOCAL,
    quantization: Annotated[str | None, typer.Option("--quantization")] = None,
    api_key_env: Annotated[str, typer.Option("--api-key-env")] = "B2M_AI_API_KEY",
    max_chars: Annotated[int, typer.Option("--max-chars")] = 6000,
    timeout_seconds: Annotated[float, typer.Option("--timeout")] = 120.0,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Cadastra ou atualiza um perfil nomeado de IA em `<data_dir>/ai_routing.yaml`."""
    try:
        profile = AIProfileConfig(
            id=profile_id,
            provider_name=provider_name,
            tier=tier,
            base_url=base_url,
            model=model,
            quantization=quantization,
            api_key_env=api_key_env,
            max_chars=max_chars,
            timeout_seconds=timeout_seconds,
        )
    except ValidationError as exc:
        console.print(f"[red]Perfil inválido:[/red]\n{exc}")
        raise typer.Exit(code=1) from exc

    upsert_profile(data_dir, profile)
    console.print(
        f"[green]Perfil {profile.id!r} salvo[/green] "
        f"({profile.provider_name} / {profile.model}, tier={profile.tier.value})"
    )


@ai_app.command("set-route")
def cmd_ai_set_route(
    catalog: Annotated[str | None, typer.Option("--catalog")] = None,
    synthesis: Annotated[str | None, typer.Option("--synthesis")] = None,
    roteiro: Annotated[str | None, typer.Option("--roteiro")] = None,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Define qual perfil de IA atende cada tarefa (`catalog`, `synthesis`, `roteiro`)."""
    try:
        store = set_task_routes(
            data_dir,
            catalog=catalog,
            synthesis=synthesis,
            roteiro=roteiro,
        )
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print("[green]Roteamento atualizado:[/green]")
    console.print(f"  catalog:   {store.routing.catalog or '-'}")
    console.print(f"  synthesis: {store.routing.synthesis or '-'}")
    console.print(f"  roteiro:   {store.routing.roteiro or '-'}")


@ai_app.command("profiles")
def cmd_ai_profiles(
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Lista perfis de IA configurados e o roteamento ativo por tarefa."""
    store = load_routing_store(data_dir)
    if not store.profiles:
        console.print("[yellow]Nenhum perfil configurado. Use 'b2m ai add-profile'.[/yellow]")
        return

    table = Table(title="Perfis de IA")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Provedor")
    table.add_column("Modelo")
    table.add_column("Tier", style="magenta")
    table.add_column("MaxChars", justify="right")
    for p in store.profiles.values():
        table.add_row(p.id, p.provider_name, p.model, p.tier.value, str(p.max_chars))
    console.print(table)
    console.print(
        f"Rotas ativas -> catalog={store.routing.catalog or '-'} | "
        f"synthesis={store.routing.synthesis or '-'} | "
        f"roteiro={store.routing.roteiro or '-'}"
    )


@app.command("catalog")
def cmd_catalog(
    max_items: Annotated[int, typer.Option("--max-items")] = 20,
    bookmark_id: Annotated[str | None, typer.Option("--bookmark-id")] = None,
    profile: Annotated[str | None, typer.Option("--profile")] = None,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Executa triagem/catalogação rápida (`TaskKind.CATALOG`) com o perfil leve configurado."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    store = load_routing_store(data_dir)
    try:
        resolved = resolve_profile_for_task(store, TaskKind.CATALOG, override_profile_id=profile)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    with ConfiguredAIRouter(
        store,
        task_overrides={TaskKind.CATALOG: resolved.id},
    ) as router:
        if bookmark_id:
            try:
                item_res = catalog_bookmark(repo, router, bookmark_id, max_chars=resolved.max_chars)
            except (KeyError, ValueError, PrivacyPolicyViolation) as exc:
                console.print(f"[red]Falha na catalogação:[/red] {exc}")
                raise typer.Exit(code=1) from exc
            console.print(
                f"[green]Catalogado {item_res.bookmark_id}[/green] "
                f"(valor={item_res.operational_value}, "
                f"tópicos={', '.join(item_res.topics_assigned) or '-'})"
            )
        else:
            batch = catalog_pending_batch(
                repo,
                router,
                max_items=max_items,
                max_chars=resolved.max_chars,
            )
            console.print(f"[green]Lote de catálogo concluído[/green] (job: {batch.job_id})")
            console.print(
                f"  Processados={batch.processed} | Catalogados={batch.cataloged} | "
                f"Logins descartados={batch.discarded_login} | Falhas={batch.failed}"
            )


@app.command("synthesize")
def cmd_synthesize(
    bookmark_id: Annotated[str, typer.Argument()],
    base_url: Annotated[str | None, typer.Option("--base-url")] = None,
    model: Annotated[str | None, typer.Option("--model")] = None,
    profile: Annotated[str | None, typer.Option("--profile")] = None,
    provider_name: Annotated[str, typer.Option("--provider")] = "llama.cpp",
    tier: Annotated[ProviderTier, typer.Option("--tier")] = ProviderTier.LOCAL,
    quantization: Annotated[str | None, typer.Option("--quantization")] = None,
    api_key_env: Annotated[str, typer.Option("--api-key-env")] = "B2M_AI_API_KEY",
    budget_limit: Annotated[float | None, typer.Option("--budget-usd")] = None,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Gera nova síntese imutável (usa rota `synthesis` se --base-url/--model omitidos)."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()

    if base_url and model:
        cfg = ProviderConfig(
            name=provider_name,
            tier=tier,
            base_url=base_url,
            model=model,
            api_key=os.environ.get(api_key_env, ""),
            quantization=quantization,
        )
        max_chars = 6000
    else:
        store = load_routing_store(data_dir)
        try:
            resolved = resolve_profile_for_task(
                store, TaskKind.SYNTHESIS, override_profile_id=profile
            )
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        cfg = resolved.to_provider_config()
        max_chars = resolved.max_chars

    with OpenAICompatibleProvider(cfg) as provider:
        router = AIRouter(
            {TaskKind.SYNTHESIS: provider},
            budget_guard=BudgetGuard(limit_usd=budget_limit),
        )
        try:
            res = synthesize_bookmark(repo, router, bookmark_id, max_chars=max_chars)
        except (KeyError, ValueError, PrivacyPolicyViolation) as exc:
            console.print(f"[red]Falha na síntese:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Síntese v{res.version} gravada[/green] ({res.synthesis_id}) "
        f"em {res.latency_ms:.0f} ms"
    )
    console.print(
        f"  Citações verificadas: {res.grounded_citations}/{res.total_citations} | "
        f"Tópicos atribuídos: {', '.join(res.topics_assigned) or '-'}"
    )


@app.command("simulate-cost")
def cmd_simulate_cost(
    cost_in: Annotated[float, typer.Option("--cost-in", help="USD por 1M tokens de entrada.")],
    cost_out: Annotated[float, typer.Option("--cost-out", help="USD por 1M tokens de saída.")],
    budget_usd: Annotated[float | None, typer.Option("--budget-usd")] = None,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Simula o custo de sintetizar todas as extrações atuais antes de rodar um lote."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    with repo.db.transaction() as conn:
        rows = conn.execute("SELECT LENGTH(clean_text) AS n FROM extractions").fetchall()
    lengths = [int(r["n"] or 0) for r in rows]
    cfg = ProviderConfig(
        name="simulation",
        tier=ProviderTier.REMOTO_PUBLICO,
        base_url="http://localhost",
        model="simulation",
        cost_per_1m_input_usd=cost_in,
        cost_per_1m_output_usd=cost_out,
    )
    sim = simulate_batch_cost(lengths, cfg, budget_limit_usd=budget_usd)
    console.print(f"Itens simulados:   {sim.item_count}")
    console.print(f"Tokens entrada:    ~{sim.estimated_input_tokens}")
    console.print(f"Tokens saída:      ~{sim.estimated_output_tokens}")
    console.print(f"Custo estimado:    ${sim.estimated_total_usd:.4f}")
    if sim.budget_limit_usd is not None:
        status_txt = "[green]DENTRO[/green]" if sim.within_budget else "[red]EXCEDE[/red]"
        console.print(f"Teto (${sim.budget_limit_usd:.4f}): {status_txt}")


@app.command("benchmark-models")
def cmd_benchmark_models(
    base_url: Annotated[str, typer.Option("--base-url")],
    models: Annotated[list[str], typer.Option("--model", help="ID(s) do modelo no servidor.")],
    dataset: Annotated[Path, typer.Option("--dataset")] = Path("benchmarks/golden_catalog_v1.json"),
    api_key_env: Annotated[str, typer.Option("--api-key-env")] = "B2M_AI_API_KEY",
    out_md: Annotated[Path | None, typer.Option("--out-md")] = None,
) -> None:
    """Avalia modelos locais no conjunto de referência com gabarito (PROJECT.md §12)."""
    cases = load_golden_dataset(dataset)
    api_key = os.environ.get(api_key_env, "")
    summaries = []
    for model_id in models:
        cfg = ProviderConfig(
            name="local-benchmark",
            tier=ProviderTier.LOCAL,
            base_url=base_url,
            api_key=api_key,
            model=model_id,
        )
        summaries.append(evaluate_model_on_dataset(cfg, cases))

    md = render_benchmark_markdown(summaries, dataset_name=dataset.stem)
    if out_md is not None:
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md, encoding="utf-8")
        console.print(f"[green]Relatório gravado em {out_md}[/green]")
    console.print(md)


@roteiro_app.command("generate")
def cmd_roteiro_generate(
    roteiro_id: Annotated[str, typer.Option("--id", help="Slug único do roteiro.")],
    title: Annotated[str, typer.Option("--title")],
    use_case: Annotated[RoteiroUseCase, typer.Option("--use-case")],
    objective: Annotated[str, typer.Option("--objective")],
    bookmarks: Annotated[
        list[str],
        typer.Option("--bookmark", help="ID(s) de favorito com snapshot capturado."),
    ],
    base_url: Annotated[str | None, typer.Option("--base-url")] = None,
    model: Annotated[str | None, typer.Option("--model")] = None,
    profile: Annotated[str | None, typer.Option("--profile")] = None,
    provider_name: Annotated[str, typer.Option("--provider")] = "llama.cpp",
    tier: Annotated[ProviderTier, typer.Option("--tier")] = ProviderTier.LOCAL,
    quantization: Annotated[str | None, typer.Option("--quantization")] = None,
    api_key_env: Annotated[str, typer.Option("--api-key-env")] = "B2M_AI_API_KEY",
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Gera uma nova versão de roteiro (`sintetizado`) usando a rota `roteiro` ou flags."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    if base_url and model:
        cfg = ProviderConfig(
            name=provider_name,
            tier=tier,
            base_url=base_url,
            model=model,
            api_key=os.environ.get(api_key_env, ""),
            quantization=quantization,
        )
    else:
        store = load_routing_store(data_dir)
        try:
            resolved = resolve_profile_for_task(
                store, TaskKind.ROTEIRO, override_profile_id=profile
            )
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        cfg = resolved.to_provider_config()

    with OpenAICompatibleProvider(cfg) as provider:
        router = AIRouter({TaskKind.ROTEIRO: provider})
        try:
            res = generate_roteiro_from_bookmarks(
                repo,
                router,
                roteiro_id=roteiro_id,
                title=title,
                use_case=use_case,
                objective=objective,
                bookmark_ids=bookmarks,
            )
        except (KeyError, ValueError, ValidationError, PrivacyPolicyViolation) as exc:
            console.print(f"[red]Falha ao gerar roteiro:[/red] {exc}")
            raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Roteiro {res.roteiro_id} v{res.version} gerado[/green] "
        f"({res.trust_state.value}) em {res.latency_ms:.0f} ms"
    )
    console.print(f"  Content Hash: {res.content_hash}")


@roteiro_app.command("list")
def cmd_roteiro_list(
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Lista todos os roteiros com versão vigente, estado de confiança e relatórios."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    items = list_roteiros(repo)
    if not items:
        console.print("[yellow]Nenhum roteiro cadastrado.[/yellow]")
        return

    table = Table(title=f"Roteiros ({len(items)})")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Versão", justify="right")
    table.add_column("Caso de uso")
    table.add_column("Confiança", style="bold")
    table.add_column("Priv.")
    table.add_column("Hash")
    table.add_column("Relatórios", justify="right")
    for item in items:
        table.add_row(
            item.roteiro_id,
            f"v{item.current_version}",
            item.use_case.value,
            item.trust_state.value,
            item.privacy_class.value,
            item.content_hash[:12],
            str(item.report_count),
        )
    console.print(table)


@roteiro_app.command("show")
def cmd_roteiro_show(
    roteiro_id: Annotated[str, typer.Argument()],
    version: Annotated[int | None, typer.Option("--version")] = None,
    markdown: Annotated[bool, typer.Option("--markdown")] = False,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Exibe detalhes ou espelho Markdown de um roteiro."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        spec, content_hash = get_roteiro_spec(repo, roteiro_id, version=version)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    if markdown:
        console.print(spec.to_markdown())
        return

    console.print(f"[bold cyan]{spec.roteiro_id}[/bold cyan] v{spec.version} — {spec.title}")
    console.print(
        f"  Caso de uso: {spec.use_case.value} | Confiança: {spec.trust_state.value} | "
        f"Privacidade: {spec.privacy_class.value}"
    )
    console.print(f"  Hash:        {content_hash}")
    console.print(f"  Fontes:      {len(spec.sources)} | Passos: {len(spec.steps)}")


@roteiro_app.command("review")
def cmd_roteiro_review(
    roteiro_id: Annotated[str, typer.Argument()],
    version: Annotated[int | None, typer.Option("--version")] = None,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Marca um roteiro como `revisado` após revisão humana."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        ver, state = mark_roteiro_reviewed(repo, roteiro_id, version=version)
    except (KeyError, TrustTransitionError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]{roteiro_id} v{ver} atualizado para {state.value}.[/green]")


@roteiro_app.command("obsolete")
def cmd_roteiro_obsolete(
    roteiro_id: Annotated[str, typer.Argument()],
    version: Annotated[int | None, typer.Option("--version")] = None,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Marca um roteiro como `obsoleto`."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        ver, state = mark_roteiro_obsolete(repo, roteiro_id, version=version)
    except (KeyError, TrustTransitionError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[yellow]{roteiro_id} v{ver} marcado como {state.value}.[/yellow]")


@roteiro_app.command("revise")
def cmd_roteiro_revise(
    file_path: Annotated[Path, typer.Argument(exists=True, readable=True)],
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Publica uma nova versão revisada por humano a partir de arquivo JSON/YAML."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        r_id, ver, content_hash = publish_human_revision(repo, file_path)
    except (ValueError, ValidationError, TrustTransitionError) as exc:
        console.print(f"[red]Falha ao publicar revisão:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(
        f"[green]Nova versão publicada:[/green] {r_id} v{ver} (revisado, hash={content_hash[:12]})"
    )


@roteiro_app.command("export")
def cmd_roteiro_export(
    roteiro_id: Annotated[str, typer.Argument()],
    version: Annotated[int | None, typer.Option("--version")] = None,
    out_dir: Annotated[Path, typer.Option("--out-dir")] = Path("exports/roteiros"),
    fmt: Annotated[str, typer.Option("--format", help="json ou yaml")] = "json",
    include_snapshots: Annotated[
        bool,
        typer.Option(
            "--include-snapshots",
            help="Exporta também o HTML bruto dos snapshots associados (desligado por padrão).",
        ),
    ] = False,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Exporta pacote completo para o harness externo (spec + Markdown + índice de fontes)."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        bundle = export_roteiro_bundle(
            repo,
            roteiro_id,
            out_dir,
            version=version,
            fmt=fmt,
            include_snapshots=include_snapshots,
        )
    except (KeyError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Pacote exportado:[/green] {bundle.roteiro_id} v{bundle.version} "
        f"(hash={bundle.content_hash[:12]})"
    )
    console.print(f"  Spec:     {bundle.spec_path}")
    console.print(f"  Markdown: {bundle.markdown_path}")
    console.print(f"  Fontes:   {bundle.sources_index_path}")
    if bundle.exported_snapshots:
        console.print(f"  Snapshots exportados: {len(bundle.exported_snapshots)}")


@report_app.command("ingest")
def cmd_report_ingest(
    file_path: Annotated[Path, typer.Argument(exists=True, readable=True)],
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Ingere um relatório externo (`relatorio.v1` em JSON/YAML) e atualiza confiança."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        res = ingest_report_file(repo, file_path)
    except (
        KeyError,
        ValueError,
        ValidationError,
        TrustTransitionError,
        ReportAlreadyExistsError,
    ) as exc:
        console.print(f"[red]Falha na ingestão do relatório:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    color = "green" if res.promoted else "yellow"
    console.print(f"[{color}]Relatório {res.report_id} ingerido.[/{color}]")
    console.print(f"  Hash exato:       {res.hash_matched}")
    console.print(f"  Confiança promov.: {res.promoted}")
    console.print(f"  Estado atual:     {res.resulting_trust_state.value}")
    console.print(f"  Motivo:           {res.reason}")


@report_app.command("list")
def cmd_report_list(
    roteiro_id: Annotated[str | None, typer.Option("--roteiro-id")] = None,
    version: Annotated[int | None, typer.Option("--version")] = None,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Lista relatórios de execução append-only registrados na base."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    records = list_execution_reports(repo, roteiro_id=roteiro_id, version=version)
    if not records:
        console.print("[yellow]Nenhum relatório registrado.[/yellow]")
        return

    table = Table(title=f"Relatórios de Execução ({len(records)})")
    table.add_column("Report ID", style="cyan", no_wrap=True)
    table.add_column("Roteiro", no_wrap=True)
    table.add_column("Ambiente")
    table.add_column("Conclusão", style="bold")
    table.add_column("Hash OK")
    table.add_column("Promoveu")
    for r in records:
        table.add_row(
            r.report_id,
            f"{r.roteiro_id} v{r.roteiro_version}",
            r.environment,
            r.conclusao.value,
            "SIM" if r.hash_matched else "NÃO",
            "SIM" if r.promoted_trust else "NÃO",
        )
    console.print(table)


@report_app.command("feedback")
def cmd_report_feedback(
    roteiro_id: Annotated[str, typer.Argument()],
    version: Annotated[int | None, typer.Option("--version")] = None,
    markdown: Annotated[bool, typer.Option("--markdown")] = False,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
) -> None:
    """Consolida desvios, correções em campo e alertas de degradação de um roteiro."""
    db, _, repo = _open_repo(data_dir)
    db.migrate()
    try:
        summary = summarize_roteiro_feedback(repo, roteiro_id, version=version)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    if markdown:
        console.print(render_feedback_markdown(summary))
        return

    console.print(
        f"[bold cyan]{summary.roteiro_id}[/bold cyan] v{summary.version} "
        f"({summary.current_trust_state.value})"
    )
    console.print(
        f"  Relatórios: {summary.total_reports} "
        f"(hash ok={summary.matched_hash_reports}, divergente={summary.mismatched_hash_reports})"
    )
    console.print(
        f"  Resultados: sucesso={summary.success_count}, "
        f"com_desvios={summary.success_with_deviations_count}, "
        f"falha/abortado={summary.failure_or_abort_count}"
    )
    if summary.attention_reasons:
        console.print("  [yellow]Atenção:[/yellow]")
        for reason in summary.attention_reasons:
            console.print(f"    - {reason}")


@app.command("serve")
def cmd_serve(
    host: Annotated[str, typer.Option("--host")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port")] = 8765,
    data_dir: Annotated[Path, typer.Option("--data-dir")] = DEFAULT_DATA_DIR,
    print_token: Annotated[
        bool,
        typer.Option("--print-token", help="Imprime o token Bearer local para parear a extensão."),
    ] = False,
) -> None:
    """Inicia o serviço HTTP local em 127.0.0.1 para a extensão de navegador e harness."""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        console.print(
            "[red]Recusado:[/red] por segurança (PROJECT.md §22), "
            "o serviço local só escuta em loopback (127.0.0.1 / localhost / ::1)."
        )
        raise typer.Exit(code=1)

    import uvicorn

    from bookmark_memory.api.app import create_app
    from bookmark_memory.api.security import load_or_create_local_token

    token = load_or_create_local_token(data_dir)
    console.print(f"[green]Serviço local em[/green] http://{host}:{port}")
    console.print(f"  Token armazenado em: {(data_dir / '.local_api_token').resolve()}")
    if print_token:
        console.print(f"  Bearer token: [bold]{token}[/bold]")

    fastapi_app = create_app(data_dir, api_token=token)
    uvicorn.run(fastapi_app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    app()
