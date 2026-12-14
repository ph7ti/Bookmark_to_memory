"""Geração de roteiros (`roteiro.v1`) a partir de fontes capturadas (PROJECT.md §6, §17)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, Field

from bookmark_memory.ai.router import AIRouter, TaskKind
from bookmark_memory.domain.contracts import (
    Provenance,
    RoteiroSpec,
    RoteiroStep,
    SourceReference,
)
from bookmark_memory.domain.enums import PrivacyClass, RoteiroUseCase, TrustState
from bookmark_memory.domain.privacy import PrivacyOverride
from bookmark_memory.storage.repository import FoundationRepository

ROTEIRO_PROMPT_VERSION = "roteiro-gen-v1.0"

_PRIVACY_RANK: dict[PrivacyClass, int] = {
    PrivacyClass.PUBLICO: 0,
    PrivacyClass.INTERNO: 1,
    PrivacyClass.AUTENTICADO: 2,
    PrivacyClass.PESSOAL: 3,
}

ROTEIRO_SYSTEM_PROMPT = """Você é um engenheiro de confiabilidade produzindo uma especificação
de ROTEIRO operacional (`roteiro.v1`) para um harness externo executar.

Regras invioláveis:
1. Baseie-se EXCLUSIVAMENTE nas fontes capturadas fornecidas abaixo. Nunca invente comandos,
   parâmetros ou garantias que não tenham suporte nas fontes.
2. Em casos de `diagnostico`, organize hipóteses e passos de coleta de evidência (sem afirmar
   causas sobre um sistema que você não observa).
3. Qualquer passo com `is_destructive: true` DEVE obrigatoriamente preencher `rollback` e
   `verification`, e o roteiro DEVE preencher `global_rollback`.
4. Responda EXCLUSIVAMENTE com um objeto JSON válido no formato:
{
  "preconditions": ["Pré-condição verificável 1"],
  "risks": ["Risco operacional 1"],
  "steps": [
    {
      "order": 1,
      "id": "slug-curto-do-passo",
      "title": "Título objetivo do passo",
      "action": "Ação concreta e verificável a executar",
      "expected_result": "Resultado esperado",
      "verification": "Como confirmar que o passo teve sucesso",
      "is_destructive": false,
      "rollback": null,
      "source_refs": ["<snapshot_sha256_fornecido>"]
    }
  ],
  "global_verification": "Critério final de sucesso do roteiro",
  "global_rollback": "Procedimento global de reversão (obrigatório se houver passo destrutivo)"
}
"""


class _GeneratedRoteiroBody(BaseModel):
    preconditions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    steps: list[RoteiroStep] = Field(..., min_length=1)
    global_verification: str = Field(..., min_length=5)
    global_rollback: str | None = None


@dataclass(frozen=True, slots=True)
class RoteiroGenerationResult:
    roteiro_id: str
    version: int
    content_hash: str
    trust_state: TrustState
    spec: RoteiroSpec
    provenance: Provenance
    latency_ms: float
    estimated_cost_usd: float


def _strictest_privacy(classes: list[PrivacyClass]) -> PrivacyClass:
    return max(classes, key=lambda c: _PRIVACY_RANK[c])


def generate_roteiro_from_bookmarks(
    repo: FoundationRepository,
    router: AIRouter,
    *,
    roteiro_id: str,
    title: str,
    use_case: RoteiroUseCase,
    objective: str,
    bookmark_ids: list[str],
    temperature: float = 0.1,
    privacy_override: PrivacyOverride | None = None,
) -> RoteiroGenerationResult:
    """Gera uma nova versão de roteiro (`sintetizado`) ancorada em snapshots capturados."""
    unique_ids = list(dict.fromkeys(bookmark_ids))
    if not unique_ids:
        raise ValueError(
            "É obrigatório informar ao menos um bookmark_id com snapshot capturado (§21)."
        )

    sources: list[SourceReference] = []
    privacy_classes: list[PrivacyClass] = []
    context_blocks: list[str] = []

    with repo.db.transaction() as conn:
        for bm_id in unique_ids:
            row = conn.execute(
                """
                SELECT
                    b.id AS bookmark_id,
                    b.normalized_url,
                    b.privacy_class,
                    s.content_sha256,
                    s.captured_at,
                    e.title,
                    e.clean_text,
                    ue.why_saved,
                    ue.personal_notes
                FROM bookmarks b
                JOIN snapshots s ON s.bookmark_id = b.id
                JOIN extractions e ON e.snapshot_id = s.id
                LEFT JOIN user_evaluations ue ON ue.bookmark_id = b.id
                WHERE b.id = ?
                ORDER BY s.captured_at DESC, e.created_at DESC
                LIMIT 1
                """,
                (bm_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Favorito {bm_id!r} não encontrado ou ainda sem snapshot/extração.")

            p_class = PrivacyClass(row["privacy_class"])
            privacy_classes.append(p_class)
            snap_sha = str(row["content_sha256"])
            captured_dt = datetime.fromisoformat(str(row["captured_at"]))

            sources.append(
                SourceReference(
                    bookmark_id=bm_id,
                    snapshot_sha256=snap_sha,
                    url=str(row["normalized_url"]),
                    captured_at=captured_dt,
                    note=str(row["why_saved"]) if row["why_saved"] else None,
                )
            )

            block = [
                f"### Fonte: {row['title'] or row['normalized_url']}",
                f"- bookmark_id: {bm_id}",
                f"- snapshot_sha256: {snap_sha}",
                f"- url: {row['normalized_url']}",
            ]
            if row["why_saved"]:
                block.append(f"- avaliação humana (por quê): {row['why_saved']}")
            if row["personal_notes"]:
                block.append(f"- notas humanas: {str(row['personal_notes'])[:800]}")
            block.append("--- TEXTO EXTRAÍDO ---")
            block.append(str(row["clean_text"])[:5000])
            context_blocks.append("\n".join(block))

        existing_row = conn.execute(
            "SELECT current_version FROM roteiros WHERE id = ?",
            (roteiro_id,),
        ).fetchone()
        next_version = int(existing_row["current_version"]) + 1 if existing_row else 1

    user_prompt = (
        f"ID do roteiro: {roteiro_id}\n"
        f"Título: {title}\n"
        f"Caso de uso: {use_case.value}\n"
        f"Objetivo: {objective}\n\n"
        f"=== FONTES CAPTURADAS ({len(sources)}) ===\n\n" + "\n\n".join(context_blocks)
    )

    source_hashes = [src.snapshot_sha256 for src in sources]
    llm_resp, provenance = router.invoke_json(
        task=TaskKind.ROTEIRO,
        privacy_classes=privacy_classes,
        system_prompt=ROTEIRO_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        source_hashes=source_hashes,
        prompt_version=ROTEIRO_PROMPT_VERSION,
        temperature=temperature,
        max_tokens=1800,
        privacy_override=privacy_override,
    )

    if llm_resp.parsed_json is None:
        raise ValueError(
            f"Modelo {provenance.model!r} não retornou JSON válido para o roteiro: "
            f"{llm_resp.cleaned_text[:200]!r}"
        )

    generated = _GeneratedRoteiroBody.model_validate(llm_resp.parsed_json)

    # Filtra source_refs inválidos ou garante que referências batam com snapshots fornecidos
    known_hashes = set(source_hashes)
    sanitized_steps = [
        step.model_copy(update={"source_refs": [h for h in step.source_refs if h in known_hashes]})
        for step in generated.steps
    ]

    spec = RoteiroSpec(
        roteiro_id=roteiro_id,
        version=next_version,
        title=title,
        use_case=use_case,
        objective=objective,
        trust_state=TrustState.SINTETIZADO,
        privacy_class=_strictest_privacy(privacy_classes),
        sources=sources,
        preconditions=generated.preconditions,
        risks=generated.risks,
        steps=sanitized_steps,
        global_verification=generated.global_verification,
        global_rollback=generated.global_rollback,
        provenance=provenance,
    )

    _, content_hash = repo.save_roteiro_version(spec, authored_by_human=False)

    return RoteiroGenerationResult(
        roteiro_id=roteiro_id,
        version=next_version,
        content_hash=content_hash,
        trust_state=TrustState.SINTETIZADO,
        spec=spec,
        provenance=provenance,
        latency_ms=llm_resp.latency_ms,
        estimated_cost_usd=llm_resp.estimated_cost_usd,
    )
