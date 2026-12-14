"""Contratos versionados (JSON Schema + espelho Markdown) de Roteiro e Relatório.

Implementa PROJECT.md §5, §13, §14, §17, §21 e §22:
- `RoteiroSpec` (`roteiro.v1`): com `content_hash` determinístico, exigência de ao menos
  uma fonte verificável e exigência de rollback + verificação em ações destrutivas.
- `RelatorioExecucao` (`relatorio.v1`): vínculo criptográfico com
  `(roteiro_id, roteiro_version, roteiro_hash)`.
- `Provenance`: metadados obrigatórios de geração por IA.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from bookmark_memory.domain.enums import (
    ExecutionOutcome,
    PrivacyClass,
    ProviderTier,
    RoteiroUseCase,
    StepOutcome,
    TrustState,
)
from bookmark_memory.domain.privacy import PrivacyOverride

ROTEIRO_SCHEMA_VERSION = "roteiro.v1"
RELATORIO_SCHEMA_VERSION = "relatorio.v1"


class Provenance(BaseModel):
    """Proveniência obrigatória para qualquer saída derivada por IA (PROJECT.md §13)."""

    provider: str = Field(..., min_length=1, description="Nome do provedor (ex.: ollama, openai).")
    provider_tier: ProviderTier
    model: str = Field(..., min_length=1, description="Identificador do modelo utilizado.")
    quantization: str | None = Field(
        default=None,
        description="Quantização quando aplicável a modelo local (ex.: Q4_K_M, fp16).",
    )
    prompt_version: str = Field(
        ..., min_length=1, description="Versão semântica ou hash do prompt."
    )
    temperature: float = Field(..., ge=0.0, le=2.0)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source_hashes: list[str] = Field(
        ...,
        min_length=1,
        description="Hashes SHA-256 dos snapshots/extrações usados como fonte.",
    )
    privacy_override: PrivacyOverride | None = Field(
        default=None,
        description="Registro obrigatório caso tenha havido exceção explícita de privacidade.",
    )


class SourceReference(BaseModel):
    """Referência rastreável a um favorito e seu snapshot imutável."""

    bookmark_id: str = Field(..., min_length=1)
    snapshot_sha256: str = Field(
        ...,
        pattern=r"^[a-f0-9]{64}$",
        description="SHA-256 do snapshot imutável que sustenta este ponto.",
    )
    url: str = Field(..., min_length=1)
    captured_at: datetime
    excerpt_quote: str | None = Field(
        default=None,
        description="Trecho citado do snapshot que embasa o procedimento.",
    )
    note: str | None = None


class RoteiroStep(BaseModel):
    """Um passo estruturado de um roteiro operacional."""

    order: int = Field(..., ge=1)
    id: str = Field(..., min_length=1, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    title: str = Field(..., min_length=3)
    action: str = Field(..., min_length=5, description="Descrição objetiva da ação para o harness.")
    expected_result: str = Field(..., min_length=3)
    verification: str = Field(
        ...,
        min_length=3,
        description="Como verificar se este passo atingiu o resultado esperado.",
    )
    is_destructive: bool = Field(
        default=False,
        description="Marca ações com risco de alteração irreversível, parada ou perda de dados.",
    )
    rollback: str | None = Field(
        default=None,
        description="Procedimento de reversão (obrigatório quando is_destructive=True).",
    )
    source_refs: list[str] = Field(
        default_factory=list,
        description="Lista opcional de snapshot_sha256 específicos que embasam este passo.",
    )

    @model_validator(mode="after")
    def _enforce_destructive_safety(self) -> RoteiroStep:
        # Anti-objetivo (PROJECT.md §21): nunca sugerir ação destrutiva sem rollback e verificação.
        if self.is_destructive:
            if not self.rollback or len(self.rollback.strip()) < 5:
                raise ValueError(
                    f"Passo destrutivo {self.id!r} exige procedimento de 'rollback' explícito."
                )
            if not self.verification or len(self.verification.strip()) < 5:
                raise ValueError(
                    f"Passo destrutivo {self.id!r} exige critério de 'verification' explícito."
                )
        return self


class RoteiroSpec(BaseModel):
    """Especificação canônica de roteiro executável por harness externo (`roteiro.v1`).

    Obs. de vocabulário (PROJECT.md §5, §23): este projeto produz a especificação do
    **roteiro**; a **skill** é o artefato consumido/derivado pelo harness externo.
    """

    schema_version: Literal["roteiro.v1"] = ROTEIRO_SCHEMA_VERSION
    roteiro_id: str = Field(..., min_length=3, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    version: int = Field(..., ge=1)
    title: str = Field(..., min_length=3)
    use_case: RoteiroUseCase
    objective: str = Field(..., min_length=10)
    trust_state: TrustState = TrustState.SINTETIZADO
    privacy_class: PrivacyClass = PrivacyClass.PUBLICO
    sources: list[SourceReference] = Field(
        ...,
        min_length=1,
        description="Ao menos uma fonte capturada é obrigatória (anti-objetivo PROJECT.md §21).",
    )
    preconditions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    steps: list[RoteiroStep] = Field(..., min_length=1)
    global_verification: str = Field(..., min_length=5)
    global_rollback: str | None = Field(
        default=None,
        description="Rollback global; obrigatório se qualquer passo for destrutivo.",
    )
    provenance: Provenance | None = Field(
        default=None,
        description="Obrigatória quando o roteiro é gerado por IA (estado 'sintetizado').",
    )
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("steps")
    @classmethod
    def _validate_step_uniqueness_and_order(cls, steps: list[RoteiroStep]) -> list[RoteiroStep]:
        seen_ids: set[str] = set()
        seen_orders: set[int] = set()
        for step in steps:
            if step.id in seen_ids:
                raise ValueError(f"ID de passo duplicado no roteiro: {step.id!r}")
            if step.order in seen_orders:
                raise ValueError(f"Ordem de passo duplicada no roteiro: {step.order}")
            seen_ids.add(step.id)
            seen_orders.add(step.order)
        return sorted(steps, key=lambda s: s.order)

    @model_validator(mode="after")
    def _enforce_invariants(self) -> RoteiroSpec:
        # Anti-objetivo: ações destrutivas exigem rollback global além do rollback do passo.
        has_destructive = any(step.is_destructive for step in self.steps)
        if has_destructive and (not self.global_rollback or len(self.global_rollback.strip()) < 5):
            raise ValueError("Roteiro com passos destrutivos exige 'global_rollback' preenchido.")

        # Se gerado por IA (sintetizado), proveniência é obrigatória (PROJECT.md §13).
        if self.trust_state == TrustState.SINTETIZADO and self.provenance is None:
            raise ValueError("Roteiro no estado 'sintetizado' exige metadados de 'provenance'.")

        # Valida que source_refs nos passos apontam para snapshots declarados em sources.
        known_hashes = {src.snapshot_sha256 for src in self.sources}
        for step in self.steps:
            unknown = [h for h in step.source_refs if h not in known_hashes]
            if unknown:
                raise ValueError(
                    f"Passo {step.id!r} cita snapshot(s) não listados em 'sources': {unknown}"
                )

        return self

    def canonical_payload_for_hash(self) -> dict[str, Any]:
        """Retorna payload canônico substantivo usado para calcular `content_hash`.

        Exclui campos mutáveis de ciclo de vida (`trust_state`, `updated_at`) para que
        a promoção para `validado_em_execucao` após relatório não invalide o próprio hash,
        enquanto qualquer mudança em passos, pré-condições, riscos, fontes, rollback ou
        verificação altera o hash imediatamente.
        """
        data = self.model_dump(mode="json")
        data.pop("trust_state", None)
        data.pop("updated_at", None)
        return data

    def compute_content_hash(self) -> str:
        """Calcula SHA-256 determinístico do conteúdo substantivo do roteiro."""
        canonical_json = json.dumps(
            self.canonical_payload_for_hash(),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    def to_markdown(self) -> str:
        """Gera espelho Markdown determinístico legível por humano (PROJECT.md §16, §17)."""
        content_hash = self.compute_content_hash()
        lines: list[str] = [
            "---",
            f"schema_version: {self.schema_version}",
            f"roteiro_id: {self.roteiro_id}",
            f"version: {self.version}",
            f"content_hash: {content_hash}",
            f"use_case: {self.use_case.value}",
            f"trust_state: {self.trust_state.value}",
            f"privacy_class: {self.privacy_class.value}",
            "---",
            "",
            f"# {self.title}",
            "",
            f"> **Estado de confiança:** `{self.trust_state.value}` | "
            f"**Caso de uso:** `{self.use_case.value}` | "
            f"**Versão:** `v{self.version}` | "
            f"**Hash:** `{content_hash[:12]}`",
            "",
            "## Objetivo",
            "",
            self.objective,
            "",
        ]

        if self.preconditions:
            lines.append("## Pré-condições")
            lines.append("")
            for item in self.preconditions:
                lines.append(f"- {item}")
            lines.append("")

        if self.risks:
            lines.append("## Riscos conhecidos")
            lines.append("")
            for item in self.risks:
                lines.append(f"- {item}")
            lines.append("")

        lines.append("## Passos")
        lines.append("")
        for step in self.steps:
            destructive_badge = " **[AÇÃO DESTRUTIVA]**" if step.is_destructive else ""
            lines.append(f"### {step.order}. {step.title} (`{step.id}`){destructive_badge}")
            lines.append("")
            lines.append(f"- **Ação:** {step.action}")
            lines.append(f"- **Resultado esperado:** {step.expected_result}")
            lines.append(f"- **Verificação:** {step.verification}")
            if step.rollback:
                lines.append(f"- **Rollback:** {step.rollback}")
            if step.source_refs:
                refs = ", ".join(f"`{h[:12]}`" for h in step.source_refs)
                lines.append(f"- **Snapshots citados:** {refs}")
            lines.append("")

        lines.append("## Verificação global")
        lines.append("")
        lines.append(self.global_verification)
        lines.append("")

        if self.global_rollback:
            lines.append("## Rollback global")
            lines.append("")
            lines.append(self.global_rollback)
            lines.append("")

        lines.append("## Fontes e Snapshots")
        lines.append("")
        for idx, src in enumerate(self.sources, start=1):
            lines.append(
                f"{idx}. {src.url} — bookmark `{src.bookmark_id}`, "
                f"snapshot `{src.snapshot_sha256[:12]}`, "
                f"capturado em `{src.captured_at.isoformat()}`"
            )
            if src.excerpt_quote:
                lines.append(f"   > {src.excerpt_quote}")
        lines.append("")

        if self.provenance:
            lines.append("## Proveniência")
            lines.append("")
            lines.append(
                f"- **Provedor / Modelo:** `{self.provenance.provider}` "
                f"(`{self.provenance.provider_tier.value}`) / `{self.provenance.model}`"
            )
            if self.provenance.quantization:
                lines.append(f"- **Quantização:** `{self.provenance.quantization}`")
            lines.append(
                f"- **Prompt:** `{self.provenance.prompt_version}` | "
                f"**Temperatura:** `{self.provenance.temperature}`"
            )
            lines.append(f"- **Gerado em:** `{self.provenance.created_at.isoformat()}`")
            lines.append("")

        return "\n".join(lines).rstrip() + "\n"


class StepExecutionResult(BaseModel):
    """Resultado de um passo reportado pelo harness externo."""

    step_id: str = Field(..., min_length=1)
    outcome: StepOutcome
    observed_output: str | None = None
    deviation: str | None = None
    correction_applied: str | None = None
    duration_seconds: float | None = Field(default=None, ge=0.0)


class RelatorioExecucao(BaseModel):
    """Relatório append-only devolvido pelo harness externo (`relatorio.v1`)."""

    schema_version: Literal["relatorio.v1"] = RELATORIO_SCHEMA_VERSION
    report_id: str = Field(..., min_length=3, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
    roteiro_id: str = Field(..., min_length=3, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    roteiro_version: int = Field(..., ge=1)
    roteiro_hash: str = Field(
        ...,
        pattern=r"^[a-f0-9]{64}$",
        description="SHA-256 exato do roteiro executado pelo harness.",
    )
    harness_name: str = Field(..., min_length=1)
    harness_version: str | None = None
    environment: str = Field(
        ...,
        min_length=2,
        description="Identificação do ambiente de execução (ex.: homelab-debian12, staging).",
    )
    executed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    executed_by: str = Field(default="harness")
    steps_executed: list[StepExecutionResult] = Field(..., min_length=1)
    deviations: list[str] = Field(default_factory=list)
    corrections_applied: list[str] = Field(default_factory=list)
    conclusao: ExecutionOutcome
    notes: str | None = None


def load_structured_file(path: Path) -> dict[str, Any]:
    """Lê um arquivo JSON ou YAML em dicionário Python."""
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        loaded = yaml.safe_load(raw)
    else:
        loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        raise ValueError(f"Esperado objeto JSON/YAML na raiz de {path}.")
    return loaded


def export_json_schemas(output_dir: Path) -> tuple[Path, Path]:
    """Exporta JSON Schemas versionados para `roteiro.v1` e `relatorio.v1`."""
    output_dir.mkdir(parents=True, exist_ok=True)
    roteiro_path = output_dir / f"{ROTEIRO_SCHEMA_VERSION}.schema.json"
    relatorio_path = output_dir / f"{RELATORIO_SCHEMA_VERSION}.schema.json"

    roteiro_schema = RoteiroSpec.model_json_schema()
    relatorio_schema = RelatorioExecucao.model_json_schema()

    roteiro_path.write_text(
        json.dumps(roteiro_schema, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    relatorio_path.write_text(
        json.dumps(relatorio_schema, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return roteiro_path, relatorio_path
