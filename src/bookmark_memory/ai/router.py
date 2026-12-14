"""Roteador de IA por tarefa com hard gate de privacidade e orçamento (PROJECT.md §12, §15, §18)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from bookmark_memory.ai.providers import LLMResponse, OpenAICompatibleProvider, ProviderConfig
from bookmark_memory.domain.contracts import Provenance
from bookmark_memory.domain.enums import PrivacyClass
from bookmark_memory.domain.privacy import PrivacyOverride, enforce_privacy_policy


class TaskKind(StrEnum):
    """Tarefas roteáveis para provedores distintos (PROJECT.md §12)."""

    CATALOG = "catalog"
    SYNTHESIS = "synthesis"
    ROTEIRO = "roteiro"


class BudgetExceededError(RuntimeError):
    """Disparado quando uma operação ou lote excederia o limite financeiro configurado."""


@dataclass(frozen=True, slots=True)
class CostSimulation:
    """Simulação prévia de custo de um lote antes da execução (PROJECT.md §18)."""

    item_count: int
    estimated_input_tokens: int
    estimated_output_tokens: int
    estimated_total_usd: float
    budget_limit_usd: float | None
    within_budget: bool


class BudgetGuard:
    """Controla teto financeiro por execução para evitar surpresas em acervos grandes."""

    def __init__(self, limit_usd: float | None = None) -> None:
        if limit_usd is not None and limit_usd < 0.0:
            raise ValueError("budget limit_usd não pode ser negativo.")
        self.limit_usd = limit_usd
        self.spent_usd: float = 0.0

    def ensure_can_spend(self, projected_additional_usd: float) -> None:
        if self.limit_usd is None:
            return
        if self.spent_usd + projected_additional_usd > self.limit_usd + 1e-12:
            raise BudgetExceededError(
                f"Operação bloqueada pelo teto de orçamento: "
                f"gasto atual ${self.spent_usd:.6f} + projeção ${projected_additional_usd:.6f} "
                f"excede limite ${self.limit_usd:.6f}."
            )

    def record_spend(self, amount_usd: float) -> None:
        self.spent_usd += max(0.0, amount_usd)
        if self.limit_usd is not None and self.spent_usd > self.limit_usd + 1e-12:
            raise BudgetExceededError(
                f"Execução atingiu teto de orçamento: "
                f"${self.spent_usd:.6f} > limite ${self.limit_usd:.6f}."
            )


def simulate_batch_cost(
    text_lengths_chars: Iterable[int],
    provider_config: ProviderConfig,
    *,
    estimated_output_tokens_per_item: int = 450,
    prompt_overhead_tokens: int = 300,
    budget_limit_usd: float | None = None,
) -> CostSimulation:
    """Estima custo total antes de rodar um lote (heurística conservadora de ~3.5 chars/token)."""
    lengths = list(text_lengths_chars)
    est_in = sum(prompt_overhead_tokens + int(length / 3.5) for length in lengths)
    est_out = len(lengths) * estimated_output_tokens_per_item
    total_usd = provider_config.estimate_cost_usd(est_in, est_out)
    within = budget_limit_usd is None or total_usd <= budget_limit_usd + 1e-12
    return CostSimulation(
        item_count=len(lengths),
        estimated_input_tokens=est_in,
        estimated_output_tokens=est_out,
        estimated_total_usd=total_usd,
        budget_limit_usd=budget_limit_usd,
        within_budget=within,
    )


class AIRouter:
    """Seleciona provedor por tarefa, aplica hard gate de privacidade e gera Provenance."""

    def __init__(
        self,
        providers_by_task: dict[TaskKind, OpenAICompatibleProvider],
        *,
        budget_guard: BudgetGuard | None = None,
    ) -> None:
        if not providers_by_task:
            raise ValueError("AIRouter precisa de ao menos um provedor configurado.")
        self.providers_by_task = providers_by_task
        self.budget_guard = budget_guard or BudgetGuard(limit_usd=None)

    def get_provider(self, task: TaskKind) -> OpenAICompatibleProvider:
        if task in self.providers_by_task:
            return self.providers_by_task[task]
        # Fallback para o primeiro provedor configurado se a tarefa não tiver override dedicado
        return next(iter(self.providers_by_task.values()))

    def invoke_json(
        self,
        *,
        task: TaskKind,
        privacy_classes: Iterable[PrivacyClass],
        system_prompt: str,
        user_prompt: str,
        source_hashes: list[str],
        prompt_version: str,
        temperature: float = 0.1,
        max_tokens: int = 1024,
        privacy_override: PrivacyOverride | None = None,
    ) -> tuple[LLMResponse, Provenance]:
        provider = self.get_provider(task)
        cfg = provider.config

        # 1. Hard gate de privacidade ANTES de qualquer envio de rede (PROJECT.md §15)
        used_override = enforce_privacy_policy(
            privacy_classes=privacy_classes,
            provider_tier=cfg.tier,
            override=privacy_override,
        )

        # 2. Checagem preventiva de orçamento (PROJECT.md §18)
        projected_in = int((len(system_prompt) + len(user_prompt)) / 3.5)
        projected_cost = cfg.estimate_cost_usd(projected_in, max_tokens)
        self.budget_guard.ensure_can_spend(projected_cost)

        # 3. Chamada ao provedor
        response = provider.chat_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )

        # 4. Registra gasto efetivo e monta Provenance imutável (PROJECT.md §13)
        self.budget_guard.record_spend(response.estimated_cost_usd)

        provenance = Provenance(
            provider=cfg.name,
            provider_tier=cfg.tier,
            model=response.model_used,
            quantization=cfg.quantization,
            prompt_version=prompt_version,
            temperature=temperature,
            source_hashes=source_hashes,
            privacy_override=used_override,
        )
        return response, provenance
