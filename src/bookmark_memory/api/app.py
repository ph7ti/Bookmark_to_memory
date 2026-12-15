"""Serviço HTTP local (FastAPI) para a extensão de navegador e harness externo (PROJECT.md §7, §22).

Regras garantidas:
- Escuta estritamente em `127.0.0.1` com token Bearer local + verificação de Host/Origin.
- Nunca expõe chaves de provedores de IA.
- Nunca permite promover um roteiro diretamente a `validado_em_execucao` sem relatório externo.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from bookmark_memory.ai.catalog_triage import catalog_bookmark
from bookmark_memory.ai.config import (
    ConfiguredAIRouter,
    load_routing_store,
    resolve_profile_for_task,
    set_task_routes,
)
from bookmark_memory.ai.embeddings import hybrid_search_bookmarks, index_embeddings
from bookmark_memory.ai.router import TaskKind
from bookmark_memory.ai.synthesis import LoginPageDiscardedError
from bookmark_memory.api.security import (
    LocalSecurityMiddleware,
    load_or_create_local_token,
    load_or_create_signing_key,
)
from bookmark_memory.capture.pipeline import CapturePipeline
from bookmark_memory.catalog.curation import inspect_bookmark
from bookmark_memory.catalog.search import SearchFilters, search_bookmarks
from bookmark_memory.catalog.topics import assign_topic, create_or_get_topic, list_topics
from bookmark_memory.domain.contracts import RelatorioExecucao
from bookmark_memory.domain.enums import CaptureMethod, CaptureStatus, PrivacyClass
from bookmark_memory.domain.trust import TrustTransitionError
from bookmark_memory.roteiros.review import get_roteiro_spec, list_roteiros, mark_roteiro_reviewed
from bookmark_memory.storage.cas import ContentAddressedStore
from bookmark_memory.storage.database import Database
from bookmark_memory.storage.repository import FoundationRepository


class BookmarkDeltaItem(BaseModel):
    browser_guid: str = Field(..., min_length=1)
    url: str = Field(..., min_length=1)
    title: str = Field(default="")
    folder_path: str = Field(default="")
    browser_created_at: str | None = None


class BookmarkDeltaBatch(BaseModel):
    profile_id: str = Field(..., min_length=1)
    profile_kind: str = Field(
        default="chromium", pattern=r"^(chromium|firefox|html_import|manual)$"
    )
    profile_label: str = Field(default="Browser Extension")
    machine_id: str | None = None
    items: list[BookmarkDeltaItem] = Field(..., min_length=1)


class ManualSnapshotRequest(BaseModel):
    html: str = Field(..., min_length=1)
    final_url: str = Field(..., min_length=1)
    content_type: str = Field(default="text/html; charset=utf-8")


class EvaluationRequest(BaseModel):
    why_saved: str = Field(default="")
    confidence_level: int | None = Field(default=None, ge=1, le=5)
    still_relevant: bool = True
    personal_notes: str = Field(default="")
    source_origin: str = Field(default="extension", min_length=1)


class TopicCreateRequest(BaseModel):
    name: str = Field(..., min_length=1)
    description: str = Field(default="")


class TopicAssignRequest(BaseModel):
    topic_slug: str = Field(..., min_length=1)


class AIRoutingUpdateRequest(BaseModel):
    catalog: str | None = None
    synthesis: str | None = None
    roteiro: str | None = None


class SelectiveProcessRequest(BaseModel):
    bookmark_ids: list[str] = Field(..., min_length=1, max_length=200)
    capture: bool = True
    extract: bool = True
    run_catalog: bool = False


def create_app(
    data_dir: Path,
    *,
    api_token: str | None = None,
    signing_key: str | None = None,
    allow_lan: bool = False,
) -> FastAPI:
    """Cria a aplicação FastAPI vinculada à base SQLite + CAS em `data_dir`."""
    db = Database(data_dir / "memory.db")
    db.migrate()
    cas = ContentAddressedStore(data_dir / "cas")
    repo = FoundationRepository(db, cas)
    token = api_token or load_or_create_local_token(data_dir)
    hmac_key = signing_key or load_or_create_signing_key(data_dir)

    app = FastAPI(
        title="Bookmark_to_memory Local Service",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(
        LocalSecurityMiddleware,
        api_token=token,
        signing_key=hmac_key,
        allow_lan=allow_lan,
    )
    app.state.repo = repo
    app.state.db = db
    app.state.api_token = token
    app.state.signing_key = hmac_key
    app.state.allow_lan = allow_lan

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/status")
    def status() -> dict[str, Any]:
        return {
            "schema_version": db.current_schema_version(),
            "stats": repo.get_stats(),
        }

    @app.post("/v1/bookmarks/deltas")
    def ingest_deltas(batch: BookmarkDeltaBatch) -> dict[str, Any]:
        repo.register_source_profile(
            profile_id=batch.profile_id,
            kind=batch.profile_kind,
            label=batch.profile_label,
            machine_id=batch.machine_id,
        )
        created = 0
        updated = 0
        skipped = 0
        results: list[dict[str, Any]] = []

        for item in batch.items:
            try:
                res = repo.upsert_bookmark_delta(
                    source_profile_id=batch.profile_id,
                    browser_guid=item.browser_guid,
                    url=item.url,
                    title=item.title or item.url,
                    folder_path=item.folder_path,
                    browser_created_at=item.browser_created_at,
                )
            except ValueError:
                skipped += 1
                continue

            if res.created_bookmark:
                created += 1
            else:
                updated += 1
            results.append(
                {
                    "bookmark_id": res.bookmark_id,
                    "normalized_url": res.normalized_url,
                    "privacy_class": res.privacy_class.value,
                    "capture_status": res.capture_status.value,
                    "created": res.created_bookmark,
                }
            )

        return {
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "items": results,
        }

    @app.post("/v1/bookmarks/process")
    def process_selected_bookmarks(payload: SelectiveProcessRequest) -> dict[str, Any]:
        """Processa seletivamente apenas os bookmark_ids marcados na extensão."""
        pipeline = CapturePipeline(repo)
        unique_ids = list(dict.fromkeys(payload.bookmark_ids))
        status_counts: dict[str, int] = {}
        captured = 0
        extracted = 0
        cataloged = 0
        discarded_login = 0
        catalog_errors = 0

        for bm_id in unique_ids:
            if payload.capture:
                cap = pipeline.capture_pending(bookmark_id=bm_id)
                captured += cap.captured
                for st, cnt in cap.status_counts.items():
                    status_counts[st] = status_counts.get(st, 0) + cnt
            if payload.extract:
                ext = pipeline.extract_pending(bookmark_id=bm_id)
                extracted += ext.extracted

        if extracted > 0:
            index_embeddings(repo)

        if payload.run_catalog:
            store = load_routing_store(data_dir)
            try:
                resolved = resolve_profile_for_task(store, TaskKind.CATALOG)
            except KeyError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            with ConfiguredAIRouter(store, task_overrides={TaskKind.CATALOG: resolved.id}) as rtr:
                for bm_id in unique_ids:
                    try:
                        catalog_bookmark(repo, rtr, bm_id, max_chars=resolved.max_chars)
                        cataloged += 1
                    except LoginPageDiscardedError:
                        discarded_login += 1
                    except (KeyError, ValueError):
                        catalog_errors += 1

        return {
            "processed": len(unique_ids),
            "captured": captured,
            "extracted": extracted,
            "status_counts": status_counts,
            "cataloged": cataloged,
            "discarded_login": discarded_login,
            "catalog_errors": catalog_errors,
        }

    @app.post("/v1/bookmarks/{bookmark_id}/snapshot-manual")
    def record_manual_tab_snapshot(
        bookmark_id: str,
        payload: ManualSnapshotRequest,
    ) -> dict[str, Any]:
        """Captura manual explícita da aba ativa via extensão (PROJECT.md §10)."""
        try:
            inspect_bookmark(repo, bookmark_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        snap = repo.record_snapshot(
            bookmark_id=bookmark_id,
            raw_content=payload.html.encode("utf-8"),
            content_type=payload.content_type,
            final_url=payload.final_url,
            capture_method=CaptureMethod.BROWSER_TAB_MANUAL,
            http_status=None,
        )
        CapturePipeline(repo).extract_pending(bookmark_id=bookmark_id)
        return {
            "snapshot_id": snap.snapshot_id,
            "content_sha256": snap.content_sha256,
            "byte_size": snap.byte_size,
            "deduplicated_blob": snap.deduplicated_blob,
            "capture_method": CaptureMethod.BROWSER_TAB_MANUAL.value,
        }

    @app.get("/v1/search")
    def search(
        q: str | None = None,
        mode: Annotated[str, Query(pattern=r"^(fts|hybrid)$")] = "fts",
        topic: str | None = None,
        tech: str | None = None,
        privacy: PrivacyClass | None = None,
        status_filter: Annotated[CaptureStatus | None, Query(alias="status")] = None,
        only_relevant: bool = False,
        min_confidence: Annotated[int | None, Query(ge=1, le=5)] = None,
        include_mirrors: bool = False,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> dict[str, Any]:
        filters = SearchFilters(
            query=q,
            topic=topic,
            tech=tech,
            privacy_class=privacy,
            capture_status=status_filter,
            only_relevant=only_relevant,
            min_confidence=min_confidence,
            deduplicate_groups=not include_mirrors,
            limit=limit,
        )
        hits = (
            hybrid_search_bookmarks(repo, filters)
            if mode == "hybrid" and q
            else search_bookmarks(repo, filters)
        )
        return {
            "count": len(hits),
            "hits": [asdict(h) for h in hits],
        }

    @app.get("/v1/bookmarks/{bookmark_id}")
    def get_bookmark(bookmark_id: str) -> dict[str, Any]:
        try:
            dossier = inspect_bookmark(repo, bookmark_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return asdict(dossier)

    @app.put("/v1/bookmarks/{bookmark_id}/evaluation")
    def put_evaluation(bookmark_id: str, payload: EvaluationRequest) -> dict[str, str]:
        try:
            inspect_bookmark(repo, bookmark_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        repo.save_user_evaluation(
            bookmark_id=bookmark_id,
            why_saved=payload.why_saved,
            confidence_level=payload.confidence_level,
            still_relevant=payload.still_relevant,
            personal_notes=payload.personal_notes,
            source_origin=payload.source_origin,
        )
        return {"status": "saved", "bookmark_id": bookmark_id}

    @app.get("/v1/topics")
    def get_topics() -> dict[str, Any]:
        return {"topics": [asdict(t) for t in list_topics(repo)]}

    @app.post("/v1/topics")
    def post_topic(payload: TopicCreateRequest) -> dict[str, Any]:
        topic = create_or_get_topic(
            repo,
            name=payload.name,
            description=payload.description,
            curated_by_human=True,
        )
        return asdict(topic)

    @app.post("/v1/bookmarks/{bookmark_id}/topics")
    def post_bookmark_topic(bookmark_id: str, payload: TopicAssignRequest) -> dict[str, Any]:
        try:
            assigned = assign_topic(
                repo,
                bookmark_id=bookmark_id,
                topic_slug=payload.topic_slug,
                assigned_by="human",
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"assigned": assigned, "bookmark_id": bookmark_id, "topic_slug": payload.topic_slug}

    @app.get("/v1/roteiros")
    def get_roteiros() -> dict[str, Any]:
        return {"roteiros": [asdict(r) for r in list_roteiros(repo)]}

    @app.get("/v1/roteiros/{roteiro_id}")
    def get_roteiro(roteiro_id: str, version: int | None = None) -> dict[str, Any]:
        try:
            spec, content_hash = get_roteiro_spec(repo, roteiro_id, version=version)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "content_hash": content_hash,
            "spec": spec.model_dump(mode="json"),
            "markdown": spec.to_markdown(),
        }

    @app.post("/v1/roteiros/{roteiro_id}/review")
    def review_roteiro(roteiro_id: str, version: int | None = None) -> dict[str, Any]:
        """Revisão humana na interface; nunca promove a `validado_em_execucao`."""
        try:
            ver, state = mark_roteiro_reviewed(repo, roteiro_id, version=version)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except TrustTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"roteiro_id": roteiro_id, "version": ver, "trust_state": state.value}

    @app.post("/v1/reports")
    def post_report(report: RelatorioExecucao) -> dict[str, Any]:
        """Recebe relatório de execução (`relatorio.v1`) do harness externo."""
        try:
            res = repo.ingest_execution_report(report)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except TrustTransitionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Relatório já ingerido.") from exc
        return {
            "report_id": res.report_id,
            "hash_matched": res.hash_matched,
            "promoted": res.promoted,
            "resulting_trust_state": res.resulting_trust_state.value,
            "reason": res.reason,
        }

    @app.get("/v1/ai/routing")
    def get_ai_routing() -> dict[str, Any]:
        """Retorna perfis configurados (sem chaves) e o roteamento atual por tarefa."""
        store = load_routing_store(data_dir)
        return {
            "profiles": [p.to_public_dict() for p in store.profiles.values()],
            "routing": store.routing.model_dump(mode="json"),
        }

    @app.put("/v1/ai/routing")
    def put_ai_routing(payload: AIRoutingUpdateRequest) -> dict[str, Any]:
        """Seleciona qual perfil local/remoto já cadastrado atende cada tarefa."""
        try:
            store = set_task_routes(
                data_dir,
                catalog=payload.catalog,
                synthesis=payload.synthesis,
                roteiro=payload.roteiro,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "profiles": [p.to_public_dict() for p in store.profiles.values()],
            "routing": store.routing.model_dump(mode="json"),
        }

    return app
