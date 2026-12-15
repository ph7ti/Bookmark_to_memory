"""Configuração local persistente de perfis de IA e roteamento por tarefa (PROJECT.md §12, §18).

- Armazenada em `<data_dir>/ai_routing.yaml` (fora do git).
- Guarda apenas o NOME da variável de ambiente (`api_key_env`), nunca a chave em si.
- Permite selecionar um modelo leve para `catalog` (triagem/login/tópicos) e um modelo
  mais forte para `synthesis` (síntese operacional rica) e `roteiro`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from bookmark_memory.ai.providers import OpenAICompatibleProvider, ProviderConfig
from bookmark_memory.ai.router import AIRouter, BudgetGuard, TaskKind
from bookmark_memory.domain.enums import ProviderTier

ROUTING_FILENAME = "ai_routing.yaml"


class AIProfileConfig(BaseModel):
    """Definição nomeada de um provedor/modelo configurável no serviço local."""

    id: str = Field(..., min_length=2, pattern=r"^[a-z0-9][a-z0-9_.-]*$")
    provider_name: str = Field(default="llama.cpp", min_length=1)
    tier: ProviderTier = ProviderTier.LOCAL
    base_url: str = Field(..., min_length=4)
    model: str = Field(..., min_length=1)
    quantization: str | None = None
    api_key_env: str = Field(
        default="B2M_AI_API_KEY",
        description="Nome da variável de ambiente com a chave (nunca o segredo literal).",
    )
    max_chars: int = Field(default=6000, ge=500, le=100000)
    timeout_seconds: float = Field(default=120.0, gt=1.0, le=600.0)
    cost_per_1m_input_usd: float = Field(default=0.0, ge=0.0)
    cost_per_1m_output_usd: float = Field(default=0.0, ge=0.0)

    def to_provider_config(self) -> ProviderConfig:
        api_key = os.environ.get(self.api_key_env, "") if self.api_key_env else ""
        return ProviderConfig(
            name=self.provider_name,
            tier=self.tier,
            base_url=self.base_url,
            model=self.model,
            api_key=api_key,
            quantization=self.quantization,
            timeout_seconds=self.timeout_seconds,
            cost_per_1m_input_usd=self.cost_per_1m_input_usd,
            cost_per_1m_output_usd=self.cost_per_1m_output_usd,
        )

    def to_public_dict(self) -> dict[str, Any]:
        """Representação segura para a API local e extensão (nunca expõe segredos)."""
        return {
            "id": self.id,
            "provider_name": self.provider_name,
            "tier": self.tier.value,
            "base_url": self.base_url,
            "model": self.model,
            "quantization": self.quantization,
            "max_chars": self.max_chars,
            "timeout_seconds": self.timeout_seconds,
            "has_api_key_env": bool(self.api_key_env and os.environ.get(self.api_key_env)),
        }


class TaskRoutingConfig(BaseModel):
    """Mapeamento de qual perfil atende cada tarefa."""

    catalog: str | None = None
    synthesis: str | None = None
    roteiro: str | None = None

    def get_for_task(self, task: TaskKind) -> str | None:
        if task == TaskKind.CATALOG:
            return self.catalog
        if task == TaskKind.SYNTHESIS:
            return self.synthesis
        return self.roteiro


class AIRoutingStore(BaseModel):
    """Estado persistido de perfis e roteamento em `<data_dir>/ai_routing.yaml`."""

    profiles: dict[str, AIProfileConfig] = Field(default_factory=dict)
    routing: TaskRoutingConfig = Field(default_factory=TaskRoutingConfig)


def routing_file_path(data_dir: Path) -> Path:
    return Path(data_dir) / ROUTING_FILENAME


def load_routing_store(data_dir: Path) -> AIRoutingStore:
    path = routing_file_path(data_dir)
    if not path.is_file():
        return AIRoutingStore()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return AIRoutingStore.model_validate(raw)


def save_routing_store(data_dir: Path, store: AIRoutingStore) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = routing_file_path(data_dir)
    payload = store.model_dump(mode="json")
    path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return path


def upsert_profile(data_dir: Path, profile: AIProfileConfig) -> AIRoutingStore:
    store = load_routing_store(data_dir)
    store.profiles[profile.id] = profile
    save_routing_store(data_dir, store)
    return store


def set_task_routes(
    data_dir: Path,
    *,
    catalog: str | None = None,
    synthesis: str | None = None,
    roteiro: str | None = None,
) -> AIRoutingStore:
    """Atualiza o mapeamento de tarefas validando que todos os perfis informados existem."""
    store = load_routing_store(data_dir)
    for field_name, profile_id in (
        ("catalog", catalog),
        ("synthesis", synthesis),
        ("roteiro", roteiro),
    ):
        if profile_id is None:
            continue
        if profile_id not in store.profiles:
            raise KeyError(
                f"Perfil de IA {profile_id!r} não encontrado em {routing_file_path(data_dir)}."
            )
        setattr(store.routing, field_name, profile_id)

    save_routing_store(data_dir, store)
    return store


def resolve_profile_for_task(
    store: AIRoutingStore,
    task: TaskKind,
    *,
    override_profile_id: str | None = None,
) -> AIProfileConfig:
    """Resolve o perfil efetivo para uma tarefa (com suporte a override pontual)."""
    if override_profile_id is not None:
        if override_profile_id not in store.profiles:
            raise KeyError(f"Perfil de IA {override_profile_id!r} não encontrado.")
        return store.profiles[override_profile_id]

    mapped_id = store.routing.get_for_task(task)
    if mapped_id and mapped_id in store.profiles:
        return store.profiles[mapped_id]

    raise KeyError(
        f"Nenhum perfil de IA configurado para a tarefa {task.value!r}. "
        "Configure com 'b2m ai add-profile' e 'b2m ai set-route'."
    )


class ConfiguredAIRouter:
    """Context manager que instancia `AIRouter` a partir de `AIRoutingStore` e fecha clientes."""

    def __init__(
        self,
        store: AIRoutingStore,
        *,
        task_overrides: dict[TaskKind, str] | None = None,
        budget_guard: BudgetGuard | None = None,
    ) -> None:
        self.store = store
        self.task_overrides = task_overrides or {}
        self.budget_guard = budget_guard
        self._providers_by_id: dict[str, OpenAICompatibleProvider] = {}
        self.router: AIRouter | None = None

    def __enter__(self) -> AIRouter:
        providers_by_task: dict[TaskKind, OpenAICompatibleProvider] = {}
        for task in (TaskKind.CATALOG, TaskKind.SYNTHESIS, TaskKind.ROTEIRO):
            override = self.task_overrides.get(task)
            try:
                profile = resolve_profile_for_task(self.store, task, override_profile_id=override)
            except KeyError:
                continue
            if profile.id not in self._providers_by_id:
                self._providers_by_id[profile.id] = OpenAICompatibleProvider(
                    profile.to_provider_config()
                )
            providers_by_task[task] = self._providers_by_id[profile.id]

        if not providers_by_task:
            raise KeyError(
                "Nenhum perfil de IA roteado encontrado. Configure ao menos um perfil e rota."
            )

        self.router = AIRouter(providers_by_task, budget_guard=self.budget_guard)
        return self.router

    def __exit__(self, *_: object) -> None:
        for provider in self._providers_by_id.values():
            provider.close()
        self._providers_by_id.clear()
