"""Testes da Etapa 3 — Catálogo, busca FTS5 (BM25 + filtros), tópicos e curadoria humana."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from bookmark_memory.capture.dedup import run_deduplication
from bookmark_memory.capture.pipeline import CapturePipeline
from bookmark_memory.catalog.curation import (
    export_bookmark_markdown,
    import_human_note_from_markdown,
    inspect_bookmark,
)
from bookmark_memory.catalog.search import (
    SearchFilters,
    reindex_fts,
    rrf_fuse,
    sanitize_fts_query,
    search_bookmarks,
)
from bookmark_memory.catalog.topics import (
    assign_topic,
    create_or_get_topic,
    list_topics,
    suggest_topics_from_metadata,
    unassign_topic,
)
from bookmark_memory.cli import app
from bookmark_memory.domain.contracts import Provenance
from bookmark_memory.domain.enums import CaptureMethod, PrivacyClass, ProviderTier
from bookmark_memory.storage.cas import ContentAddressedStore
from bookmark_memory.storage.database import Database
from bookmark_memory.storage.repository import FoundationRepository

runner = CliRunner()

PG_HTML = (
    b"<html><head><title>PostgreSQL Vacuum and pg_repack</title></head>"
    b"<body><article><p>Use pg_repack to reclaim table bloat in PostgreSQL without "
    b"taking exclusive locks on production tables. Monitor WAL generation and disk "
    b"throughput on Linux servers managed by systemd.</p></article></body></html>"
)

WG_HTML = (
    b"<html><head><title>WireGuard Homelab Mesh</title></head>"
    b"<body><article><p>Configure WireGuard peer AllowedIPs and PersistentKeepalive "
    b"for private homelab routing across Debian and Arch Linux hosts.</p></article></body></html>"
)


@pytest.fixture
def seeded_repo(tmp_path: Path) -> tuple[FoundationRepository, dict[str, str]]:
    db = Database(tmp_path / "memory.db")
    db.migrate()
    cas = ContentAddressedStore(tmp_path / "cas")
    repo = FoundationRepository(db, cas)
    repo.register_source_profile(profile_id="chrome", kind="chromium", label="Chrome")

    bm_pg = repo.upsert_bookmark_delta(
        source_profile_id="chrome",
        browser_guid="g-pg",
        url="https://docs.example.org/pg-repack",
        title="PG Repack",
        folder_path="Infra/Bancos de Dados",
    )
    bm_pg_mirror = repo.upsert_bookmark_delta(
        source_profile_id="chrome",
        browser_guid="g-pg-mirror",
        url="https://mirror.example.net/pg-repack",
        title="PG Repack Mirror",
        folder_path="Leitura",
    )
    bm_wg = repo.upsert_bookmark_delta(
        source_profile_id="chrome",
        browser_guid="g-wg",
        url="http://192.168.1.10/wiki/wireguard",
        title="WireGuard Internal Wiki",
        folder_path="Homelab/Rede",
    )

    repo.record_snapshot(
        bookmark_id=bm_pg.bookmark_id,
        raw_content=PG_HTML,
        content_type="text/html",
        final_url="https://docs.example.org/pg-repack",
        capture_method=CaptureMethod.HTTP_GET,
    )
    repo.record_snapshot(
        bookmark_id=bm_pg_mirror.bookmark_id,
        raw_content=PG_HTML,
        content_type="text/html",
        final_url="https://mirror.example.net/pg-repack",
        capture_method=CaptureMethod.HTTP_GET,
    )
    repo.record_snapshot(
        bookmark_id=bm_wg.bookmark_id,
        raw_content=WG_HTML,
        content_type="text/html",
        final_url="http://192.168.1.10/wiki/wireguard",
        capture_method=CaptureMethod.HTTP_GET,
    )

    CapturePipeline(repo).extract_pending()
    run_deduplication(repo)

    return repo, {
        "pg": bm_pg.bookmark_id,
        "pg_mirror": bm_pg_mirror.bookmark_id,
        "wg": bm_wg.bookmark_id,
    }


def test_sanitize_fts_query_handles_punctuation_and_phrases() -> None:
    assert sanitize_fts_query("pg_repack systemd.service") == 'pg_repack "systemd.service"'
    assert sanitize_fts_query('"exact phrase" AND postgr*') == '"exact phrase" AND postgr*'
    assert sanitize_fts_query("   ") == ""
    assert sanitize_fts_query("postgres AND") == "postgres"


def test_rrf_fuse_combines_rankings_deterministically() -> None:
    fused = rrf_fuse([["a", "b", "c"], ["b", "c", "d"]], k=60)
    assert fused[0][0] == "b"
    assert fused[1][0] == "c"


def test_search_fts_filters_and_deduplication(
    seeded_repo: tuple[FoundationRepository, dict[str, str]],
) -> None:
    repo, ids = seeded_repo

    # Busca textual deduplicada: PG e PG mirror colapsam em 1 hit com mirror_count=1
    hits = search_bookmarks(repo, SearchFilters(query="pg_repack"))
    assert len(hits) == 1
    assert hits[0].bookmark_id == ids["pg"]
    assert hits[0].mirror_count == 1
    assert hits[0].bm25_score is not None
    assert "[pg_repack]" in hits[0].snippet.lower()

    # Incluindo espelhos retorna ambos
    all_hits = search_bookmarks(repo, SearchFilters(query="pg_repack", deduplicate_groups=False))
    assert len(all_hits) == 2

    # Filtro por privacidade = interno retorna apenas a wiki local
    internal_hits = search_bookmarks(repo, SearchFilters(privacy_class=PrivacyClass.INTERNO))
    assert [h.bookmark_id for h in internal_hits] == [ids["wg"]]

    # Filtro por tecnologia detectada
    wg_hits = search_bookmarks(repo, SearchFilters(tech="wireguard"))
    assert [h.bookmark_id for h in wg_hits] == [ids["wg"]]

    # Avaliação humana: marca WG como obsoleto (still_relevant=False) e PG com confiança 5
    repo.save_user_evaluation(
        bookmark_id=ids["pg"],
        why_saved="Procedimento confiável de manutenção sem lock.",
        confidence_level=5,
        still_relevant=True,
    )
    repo.save_user_evaluation(
        bookmark_id=ids["wg"],
        why_saved="Setup antigo substituído.",
        confidence_level=2,
        still_relevant=False,
    )

    rel_hits = search_bookmarks(repo, SearchFilters(only_relevant=True))
    assert [h.bookmark_id for h in rel_hits] == [ids["pg"]]

    high_conf = search_bookmarks(repo, SearchFilters(min_confidence=4))
    assert [h.bookmark_id for h in high_conf] == [ids["pg"]]

    # Reindexação FTS5 mantém busca íntegra
    assert reindex_fts(repo) == 3
    assert len(search_bookmarks(repo, SearchFilters(query="WireGuard"))) == 1


def test_topics_human_sovereignty_and_metadata_suggestions(
    seeded_repo: tuple[FoundationRepository, dict[str, str]],
) -> None:
    repo, ids = seeded_repo

    t_db = create_or_get_topic(repo, name="Banco de Dados", description="SGBDs e tuning")
    assert t_db.slug == "banco-de-dados"
    assert t_db.curated_by_human is True

    # Atribuição humana
    assert assign_topic(repo, bookmark_id=ids["pg"], topic_slug="banco-de-dados") is True

    # IA exige proveniência
    with pytest.raises(ValueError, match="provenance"):
        assign_topic(repo, bookmark_id=ids["pg"], topic_slug="banco-de-dados", assigned_by="ai")

    prov = Provenance(
        provider="ollama",
        provider_tier=ProviderTier.LOCAL,
        model="lfm2.5-7b",
        prompt_version="topic-v1",
        temperature=0.0,
        source_hashes=["a" * 64],
    )
    # IA NÃO sobrescreve atribuição humana existente
    assert (
        assign_topic(
            repo,
            bookmark_id=ids["pg"],
            topic_slug="banco-de-dados",
            assigned_by="ai",
            confidence=0.7,
            provenance=prov,
        )
        is False
    )

    # Filtro de busca por tópico
    topic_hits = search_bookmarks(repo, SearchFilters(topic="banco-de-dados"))
    assert [h.bookmark_id for h in topic_hits] == [ids["pg"]]

    # Sugestões determinísticas a partir de pastas + tecnologias
    suggestions = suggest_topics_from_metadata(repo, ids["pg"])
    assert "infra" in suggestions
    assert "bancos-de-dados" in suggestions
    assert "postgresql" in suggestions

    topics = list_topics(repo)
    assert topics[0].bookmark_count == 1
    assert unassign_topic(repo, bookmark_id=ids["pg"], topic_slug="banco-de-dados") is True
    assert list_topics(repo)[0].bookmark_count == 0


def test_one_way_markdown_mirror_and_explicit_obsidian_import(
    seeded_repo: tuple[FoundationRepository, dict[str, str]],
    tmp_path: Path,
) -> None:
    """Critério (§16, §18): Obsidian é espelho de uma via; volta só via import explícito."""
    repo, ids = seeded_repo

    dossier = inspect_bookmark(repo, ids["pg"])
    assert len(dossier.snapshots) == 1
    assert len(dossier.mirrors) == 1

    # Exporta espelho Markdown de uma via (sem vazar HTML bruto do snapshot)
    md_path = export_bookmark_markdown(repo, ids["pg"], tmp_path / "vault")
    md_text = md_path.read_text(encoding="utf-8")
    assert "mirror_mode: one_way_generated" in md_text
    assert "source_of_truth: sqlite" in md_text
    assert "<article>" not in md_text

    # Usuário edita a nota no Obsidian e promove explicitamente com import_human_note_from_markdown
    edited_md = (
        md_text.replace("why_saved: ''", "why_saved: 'Validado em manutenção real'").replace(
            "confidence_level: null", "confidence_level: 5"
        )
        + "\n### Nota do operador\nFunciona bem com `--jobs 2`.\n"
    )
    md_path.write_text(edited_md, encoding="utf-8")

    imported = import_human_note_from_markdown(repo, md_path)
    assert imported.bookmark_id == ids["pg"]
    assert imported.source_origin == f"obsidian_import:{md_path.resolve()}"
    assert imported.confidence_level == 5

    saved_eval = repo.get_user_evaluation(ids["pg"])
    assert saved_eval is not None
    assert saved_eval["source_origin"] == f"obsidian_import:{md_path.resolve()}"
    assert "Funciona bem com `--jobs 2`" in saved_eval["personal_notes"]


def test_cli_stage3_end_to_end(
    seeded_repo: tuple[FoundationRepository, dict[str, str]],
    tmp_path: Path,
) -> None:
    repo, ids = seeded_repo
    data_dir = repo.db.db_path.parent

    res_t = runner.invoke(app, ["topic", "create", "PostgreSQL", "--data-dir", str(data_dir)])
    assert res_t.exit_code == 0

    res_a = runner.invoke(
        app, ["topic", "assign", ids["pg"], "postgresql", "--data-dir", str(data_dir)]
    )
    assert res_a.exit_code == 0

    res_eval = runner.invoke(
        app,
        [
            "evaluate",
            ids["pg"],
            "--why",
            "Referência de bloat",
            "--confidence",
            "5",
            "--data-dir",
            str(data_dir),
        ],
    )
    assert res_eval.exit_code == 0

    res_search = runner.invoke(
        app,
        ["search", "pg_repack", "--topic", "postgresql", "--data-dir", str(data_dir)],
    )
    assert res_search.exit_code == 0
    assert ids["pg"] in res_search.stdout

    res_show = runner.invoke(app, ["show", ids["pg"], "--data-dir", str(data_dir)])
    assert res_show.exit_code == 0
    assert "Referência de bloat" in res_show.stdout

    export_dir = tmp_path / "md_out"
    res_exp = runner.invoke(
        app, ["export-md", ids["pg"], "--out-dir", str(export_dir), "--data-dir", str(data_dir)]
    )
    assert res_exp.exit_code == 0
    exported_files = list(export_dir.glob("*.md"))
    assert len(exported_files) == 1

    res_imp = runner.invoke(
        app, ["import-note", str(exported_files[0]), "--data-dir", str(data_dir)]
    )
    assert res_imp.exit_code == 0
    assert "obsidian_import:" in res_imp.stdout
