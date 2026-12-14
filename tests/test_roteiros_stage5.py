"""Testes da Etapa 5 — Geração, revisão humana, versionamento e exportação de roteiros."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from bookmark_memory.ai.providers import OpenAICompatibleProvider, ProviderConfig
from bookmark_memory.ai.router import AIRouter, TaskKind
from bookmark_memory.capture.pipeline import CapturePipeline
from bookmark_memory.cli import app
from bookmark_memory.domain.enums import (
    CaptureMethod,
    PrivacyClass,
    ProviderTier,
    RoteiroUseCase,
    TrustState,
)
from bookmark_memory.domain.privacy import PrivacyPolicyViolation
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

runner = CliRunner()

PG_HTML = (
    b"<html><head><title>PostgreSQL pg_repack Runbook</title></head>"
    b"<body><article><p>Verify 2x free disk space before running pg_repack --table orders. "
    b"If interrupted, clean temporary repack.log_* tables.</p></article></body></html>"
)

INTERNAL_WIKI_HTML = (
    b"<html><head><title>Internal DB Host Layout</title></head>"
    b"<body><article><p>Primary PostgreSQL cluster runs on db01.internal "
    b"with data on /var/lib/pg.</p>"
    b"</article></body></html>"
)


def _mock_roteiro_provider(
    payload: dict[str, object],
    *,
    tier: ProviderTier = ProviderTier.LOCAL,
    model: str = "qwen3-4b-instruct",
) -> OpenAICompatibleProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": model,
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 350, "completion_tokens": 250},
            },
        )

    cfg = ProviderConfig(
        name="mock-llama",
        tier=tier,
        base_url="http://mock.local/v1",
        model=model,
        quantization="Q4_K_M",
    )
    client = httpx.Client(base_url=cfg.base_url, transport=httpx.MockTransport(handler))
    return OpenAICompatibleProvider(cfg, client=client)


@pytest.fixture
def seeded_repo(tmp_path: Path) -> tuple[FoundationRepository, dict[str, str]]:
    db = Database(tmp_path / "memory.db")
    db.migrate()
    cas = ContentAddressedStore(tmp_path / "cas")
    repo = FoundationRepository(db, cas)
    repo.register_source_profile(profile_id="chrome", kind="chromium", label="Chrome")

    bm_pub = repo.upsert_bookmark_delta(
        source_profile_id="chrome",
        browser_guid="g-pub",
        url="https://docs.example.org/pg-repack",
        title="PG Repack",
    )
    bm_int = repo.upsert_bookmark_delta(
        source_profile_id="chrome",
        browser_guid="g-int",
        url="http://192.168.1.20/wiki/db01",
        title="DB01 Internal Layout",
    )
    s_pub = repo.record_snapshot(
        bookmark_id=bm_pub.bookmark_id,
        raw_content=PG_HTML,
        content_type="text/html",
        final_url="https://docs.example.org/pg-repack",
        capture_method=CaptureMethod.HTTP_GET,
    )
    s_int = repo.record_snapshot(
        bookmark_id=bm_int.bookmark_id,
        raw_content=INTERNAL_WIKI_HTML,
        content_type="text/html",
        final_url="http://192.168.1.20/wiki/db01",
        capture_method=CaptureMethod.HTTP_GET,
    )
    CapturePipeline(repo).extract_pending()
    return repo, {
        "pub": bm_pub.bookmark_id,
        "int": bm_int.bookmark_id,
        "pub_sha": s_pub.content_sha256,
        "int_sha": s_int.content_sha256,
    }


def _valid_llm_body(snap_sha: str) -> dict[str, object]:
    return {
        "preconditions": ["Espaço livre >= 2x o tamanho da tabela alvo"],
        "risks": ["Aumento temporário de I/O durante reescrita"],
        "steps": [
            {
                "order": 1,
                "id": "checar-disco",
                "title": "Verificar espaço livre",
                "action": "Checar espaço disponível na partição /var/lib/pg.",
                "expected_result": "Espaço livre suficiente.",
                "verification": (
                    "Confirmar >= 2x tamanho da tabela via df e pg_total_relation_size."
                ),
                "is_destructive": False,
                "rollback": None,
                "source_refs": [snap_sha],
            },
            {
                "order": 2,
                "id": "rodar-repack",
                "title": "Executar pg_repack na tabela orders",
                "action": "Executar pg_repack --table orders em janela controlada.",
                "expected_result": "Tabela compactada sem lock exclusivo prolongado.",
                "verification": "Verificar redução de tamanho e consultas saudáveis.",
                "is_destructive": True,
                "rollback": "Interromper execução e remover tabelas temporárias repack.log_*.",
                "source_refs": [snap_sha],
            },
        ],
        "global_verification": "Tamanho da tabela reduzido e aplicação respondendo normalmente.",
        "global_rollback": "Cancelar pg_repack e limpar objetos temporários repack.log_*.",
    }


def test_generate_roteiro_enforces_privacy_hard_gate_and_anti_objectives(
    seeded_repo: tuple[FoundationRepository, dict[str, str]],
) -> None:
    repo, ids = seeded_repo

    # 1. Bloqueia envio de contexto misto (público + interno) para provedor remoto público
    remote_pub = _mock_roteiro_provider(
        _valid_llm_body(ids["pub_sha"]),
        tier=ProviderTier.REMOTO_PUBLICO,
        model="public-llm",
    )
    with pytest.raises(PrivacyPolicyViolation):
        generate_roteiro_from_bookmarks(
            repo,
            AIRouter({TaskKind.ROTEIRO: remote_pub}),
            roteiro_id="pg-repack-db01",
            title="Compactar orders em db01",
            use_case=RoteiroUseCase.MANUTENCAO,
            objective="Reduzir bloat da tabela orders no servidor db01 sem downtime.",
            bookmark_ids=[ids["pub"], ids["int"]],
        )

    # 2. Rejeita roteiro gerado por IA com passo destrutivo sem rollback (anti-objetivo §21)
    unsafe_body = _valid_llm_body(ids["pub_sha"])
    unsafe_body["steps"][1]["rollback"] = None  # type: ignore[index]
    unsafe_provider = _mock_roteiro_provider(unsafe_body, tier=ProviderTier.LOCAL)
    with pytest.raises(ValidationError, match="rollback"):
        generate_roteiro_from_bookmarks(
            repo,
            AIRouter({TaskKind.ROTEIRO: unsafe_provider}),
            roteiro_id="pg-unsafe",
            title="Roteiro sem rollback",
            use_case=RoteiroUseCase.MANUTENCAO,
            objective="Testar bloqueio de ação destrutiva sem rollback.",
            bookmark_ids=[ids["pub"]],
        )

    # 3. Geração local válida com fontes mista herda privacidade mais restritiva (`interno`)
    local_provider = _mock_roteiro_provider(
        _valid_llm_body(ids["pub_sha"]), tier=ProviderTier.LOCAL
    )
    res = generate_roteiro_from_bookmarks(
        repo,
        AIRouter({TaskKind.ROTEIRO: local_provider}),
        roteiro_id="pg-repack-db01",
        title="Compactar orders em db01",
        use_case=RoteiroUseCase.MANUTENCAO,
        objective="Reduzir bloat da tabela orders no servidor db01 sem downtime.",
        bookmark_ids=[ids["pub"], ids["int"]],
    )
    assert res.version == 1
    assert res.trust_state == TrustState.SINTETIZADO
    assert res.spec.privacy_class == PrivacyClass.INTERNO
    assert len(res.spec.sources) == 2


def test_review_revision_and_export_bundle_for_harness(
    seeded_repo: tuple[FoundationRepository, dict[str, str]],
    tmp_path: Path,
) -> None:
    repo, ids = seeded_repo
    local_provider = _mock_roteiro_provider(
        _valid_llm_body(ids["pub_sha"]), tier=ProviderTier.LOCAL
    )

    gen = generate_roteiro_from_bookmarks(
        repo,
        AIRouter({TaskKind.ROTEIRO: local_provider}),
        roteiro_id="pg-repack-ops",
        title="Manutenção pg_repack",
        use_case=RoteiroUseCase.MANUTENCAO,
        objective="Compactar tabela orders com verificação e rollback.",
        bookmark_ids=[ids["pub"]],
    )
    assert len(list_roteiros(repo)) == 1

    # Revisão humana: sintetizado -> revisado
    ver, state = mark_roteiro_reviewed(repo, "pg-repack-ops")
    assert (ver, state) == (1, TrustState.REVISADO)

    # Exportação padrão (sem snapshots brutos por política de retenção §10)
    bundle_dir = tmp_path / "bundle_default"
    bundle = export_roteiro_bundle(repo, "pg-repack-ops", bundle_dir, fmt="yaml")
    assert bundle.spec_path.suffix == ".yaml"
    assert bundle.markdown_path.is_file()
    assert bundle.sources_index_path.is_file()
    assert bundle.exported_snapshots == []
    assert not (bundle_dir / "snapshots").exists()

    index_data = json.loads(bundle.sources_index_path.read_text(encoding="utf-8"))
    assert index_data["content_hash"] == gen.content_hash
    assert index_data["trust_state"] == "revisado"
    assert index_data["snapshots_included"] is False
    assert index_data["sources"][0]["cas_verified"] is True

    # Exportação explícita com snapshots
    bundle_with_snaps = export_roteiro_bundle(
        repo,
        "pg-repack-ops",
        tmp_path / "bundle_full",
        fmt="json",
        include_snapshots=True,
    )
    assert len(bundle_with_snaps.exported_snapshots) == 1
    assert bundle_with_snaps.exported_snapshots[0].read_bytes() == PG_HTML

    # Revisão humana editando o YAML exportado gera v2 como `revisado` com novo hash
    edited_yaml = bundle.spec_path.read_text(encoding="utf-8").replace(
        "Compactar tabela orders com verificação e rollback.",
        "Compactar tabela orders em janela de baixo tráfego com monitoramento de WAL.",
    )
    edited_file = tmp_path / "pg-repack-ops.v2.yaml"
    edited_file.write_text(edited_yaml, encoding="utf-8")

    r_id, v2, h2 = publish_human_revision(repo, edited_file)
    assert (r_id, v2) == ("pg-repack-ops", 2)
    assert h2 != gen.content_hash
    spec_v2, _ = get_roteiro_spec(repo, "pg-repack-ops", version=2)
    assert spec_v2.trust_state == TrustState.REVISADO

    # Marcar v1 como obsoleto
    obs_ver, obs_state = mark_roteiro_obsolete(repo, "pg-repack-ops", version=1)
    assert (obs_ver, obs_state) == (1, TrustState.OBSOLETO)


def test_cli_roteiro_commands_end_to_end(
    seeded_repo: tuple[FoundationRepository, dict[str, str]],
    tmp_path: Path,
) -> None:
    repo, ids = seeded_repo
    data_dir = repo.db.db_path.parent
    local_provider = _mock_roteiro_provider(
        _valid_llm_body(ids["pub_sha"]), tier=ProviderTier.LOCAL
    )
    generate_roteiro_from_bookmarks(
        repo,
        AIRouter({TaskKind.ROTEIRO: local_provider}),
        roteiro_id="cli-pg-repack",
        title="CLI PG Repack",
        use_case=RoteiroUseCase.MANUTENCAO,
        objective="Compactar tabela via CLI.",
        bookmark_ids=[ids["pub"]],
    )

    res_list = runner.invoke(app, ["roteiro", "list", "--data-dir", str(data_dir)])
    assert res_list.exit_code == 0
    assert "cli-pg-repack" in res_list.stdout

    res_rev = runner.invoke(
        app, ["roteiro", "review", "cli-pg-repack", "--data-dir", str(data_dir)]
    )
    assert res_rev.exit_code == 0
    assert "revisado" in res_rev.stdout

    res_show = runner.invoke(
        app, ["roteiro", "show", "cli-pg-repack", "--markdown", "--data-dir", str(data_dir)]
    )
    assert res_show.exit_code == 0
    assert "# CLI PG Repack" in res_show.stdout

    out_dir = tmp_path / "cli_export"
    res_exp = runner.invoke(
        app,
        [
            "roteiro",
            "export",
            "cli-pg-repack",
            "--out-dir",
            str(out_dir),
            "--data-dir",
            str(data_dir),
        ],
    )
    assert res_exp.exit_code == 0
    assert (out_dir / "cli-pg-repack.v1.roteiro.json").is_file()
    assert (out_dir / "cli-pg-repack.v1.md").is_file()
    assert (out_dir / "cli-pg-repack.v1.sources.json").is_file()
