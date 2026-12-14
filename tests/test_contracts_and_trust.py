"""Testes dos contratos versionados e da máquina de estados de confiança."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from bookmark_memory.domain.contracts import (
    Provenance,
    RelatorioExecucao,
    RoteiroSpec,
    RoteiroStep,
    SourceReference,
    StepExecutionResult,
)
from bookmark_memory.domain.enums import (
    ExecutionOutcome,
    PrivacyClass,
    ProviderTier,
    RoteiroUseCase,
    StepOutcome,
    TrustState,
)
from bookmark_memory.domain.trust import (
    TrustTransitionError,
    evaluate_execution_promotion,
    initial_state_for_new_roteiro_version,
    validate_manual_trust_transition,
)

SAMPLE_SNAP_HASH = "a" * 64


def _sample_source() -> SourceReference:
    return SourceReference(
        bookmark_id="bm_001",
        snapshot_sha256=SAMPLE_SNAP_HASH,
        url="https://wiki.postgresql.org/wiki/Vacuum_Full",
        captured_at=datetime(2026, 12, 14, 12, 0, tzinfo=UTC),
        excerpt_quote="Use pg_repack instead of VACUUM FULL to avoid exclusive locks.",
    )


def _sample_provenance() -> Provenance:
    return Provenance(
        provider="ollama",
        provider_tier=ProviderTier.LOCAL,
        model="lfm2.5-7b",
        quantization="Q4_K_M",
        prompt_version="roteiro-prompt-v1.0",
        temperature=0.2,
        source_hashes=[SAMPLE_SNAP_HASH],
    )


def _valid_roteiro(**overrides: object) -> RoteiroSpec:
    base: dict[str, object] = {
        "roteiro_id": "pg-manutencao-bloat",
        "version": 1,
        "title": "Reduzir bloat em tabela PostgreSQL sem lock exclusivo",
        "use_case": RoteiroUseCase.MANUTENCAO,
        "objective": "Recuperar espaço em tabela com bloat alto mantendo disponibilidade.",
        "trust_state": TrustState.SINTETIZADO,
        "privacy_class": PrivacyClass.INTERNO,
        "sources": [_sample_source()],
        "preconditions": ["Espaço livre em disco >= 2x tamanho da tabela"],
        "risks": ["Aumento temporário de I/O de disco"],
        "steps": [
            RoteiroStep(
                order=1,
                id="checar-espaco",
                title="Verificar espaço livre em disco",
                action="Inspecionar espaço livre na partição de dados do PostgreSQL.",
                expected_result="Espaço livre superior ao dobro da tabela alvo.",
                verification="Confirmar percentual livre acima do limiar definido.",
                is_destructive=False,
                source_refs=[SAMPLE_SNAP_HASH],
            ),
            RoteiroStep(
                order=2,
                id="executar-repack",
                title="Recompactar tabela com pg_repack",
                action="Executar pg_repack na tabela alvo durante janela controlada.",
                expected_result="Tabela reescrita com redução mensurável de bloat.",
                verification="Comparar pg_total_relation_size antes e depois e validar queries.",
                is_destructive=True,
                rollback="Cancelar pg_repack e remover objetos temporários repack.log_*.",
                source_refs=[SAMPLE_SNAP_HASH],
            ),
        ],
        "global_verification": "Aplicação responde normalmente e tamanho da tabela reduziu.",
        "global_rollback": (
            "Interromper operação e restaurar snapshot lógico se houver inconsistência."
        ),
        "provenance": _sample_provenance(),
    }
    base.update(overrides)
    return RoteiroSpec.model_validate(base)


def test_roteiro_rejects_missing_sources_anti_objective() -> None:
    with pytest.raises(ValidationError):
        _valid_roteiro(sources=[])


def test_roteiro_rejects_destructive_step_without_rollback() -> None:
    with pytest.raises(ValidationError, match="rollback"):
        RoteiroStep(
            order=1,
            id="drop-index",
            title="Remover índice obsoleto",
            action="Executar DROP INDEX CONCURRENTLY em índice não utilizado.",
            expected_result="Índice removido.",
            verification="Confirmar remoção em pg_indexes.",
            is_destructive=True,
            rollback=None,
        )


def test_roteiro_rejects_destructive_roteiro_without_global_rollback() -> None:
    with pytest.raises(ValidationError, match="global_rollback"):
        _valid_roteiro(global_rollback=None)


def test_roteiro_rejects_sintetizado_without_provenance() -> None:
    with pytest.raises(ValidationError, match="provenance"):
        _valid_roteiro(trust_state=TrustState.SINTETIZADO, provenance=None)


def test_roteiro_rejects_unknown_step_source_ref() -> None:
    step = RoteiroStep(
        order=1,
        id="step-1",
        title="Passo com ref inexistente",
        action="Executar validação de configuração.",
        expected_result="Configuração válida.",
        verification="Saída zero sem erros.",
        source_refs=["b" * 64],
    )
    with pytest.raises(ValidationError, match="não listados em 'sources'"):
        _valid_roteiro(steps=[step], global_rollback=None)


def test_roteiro_content_hash_is_stable_across_trust_state_changes_but_sensitive_to_edits() -> None:
    r1 = _valid_roteiro()
    h1 = r1.compute_content_hash()

    # Mudar apenas trust_state não muda content_hash (permite validar sem quebrar hash)
    r1_reviewed = r1.model_copy(update={"trust_state": TrustState.REVISADO})
    assert r1_reviewed.compute_content_hash() == h1

    # Qualquer edição substantiva muda content_hash imediatamente
    r1_edited = r1.model_copy(update={"objective": "Objetivo alterado após revisão técnica."})
    assert r1_edited.compute_content_hash() != h1


def test_roteiro_markdown_mirror_contains_essential_sections() -> None:
    spec = _valid_roteiro()
    md = spec.to_markdown()
    assert spec.title in md
    assert spec.compute_content_hash() in md
    assert "**[AÇÃO DESTRUTIVA]**" in md
    assert "## Fontes e Snapshots" in md
    assert "## Rollback global" in md
    assert "## Proveniência" in md


def test_trust_machine_forbids_manual_promotion_to_validated() -> None:
    for state in (
        TrustState.BRUTO,
        TrustState.SINTETIZADO,
        TrustState.REVISADO,
        TrustState.OBSOLETO,
    ):
        with pytest.raises(TrustTransitionError):
            validate_manual_trust_transition(state, TrustState.VALIDADO_EM_EXECUCAO)

    assert validate_manual_trust_transition(TrustState.SINTETIZADO, TrustState.REVISADO) == (
        TrustState.REVISADO
    )
    assert (
        validate_manual_trust_transition(TrustState.VALIDADO_EM_EXECUCAO, TrustState.OBSOLETO)
        == TrustState.OBSOLETO
    )
    assert initial_state_for_new_roteiro_version(authored_by_human=True) == TrustState.REVISADO
    assert initial_state_for_new_roteiro_version(authored_by_human=False) == TrustState.SINTETIZADO


def test_evaluate_execution_promotion_requires_exact_hash_and_success() -> None:
    spec = _valid_roteiro()
    h = spec.compute_content_hash()

    # Hash diferente -> não promove
    state, promoted, _ = evaluate_execution_promotion(
        current_state=TrustState.REVISADO,
        expected_roteiro_id=spec.roteiro_id,
        expected_version=1,
        expected_hash=h,
        report_roteiro_id=spec.roteiro_id,
        report_version=1,
        report_hash="f" * 64,
        report_outcome=ExecutionOutcome.SUCESSO,
    )
    assert promoted is False
    assert state == TrustState.REVISADO

    # Falha com hash igual -> não promove
    state, promoted, _ = evaluate_execution_promotion(
        current_state=TrustState.REVISADO,
        expected_roteiro_id=spec.roteiro_id,
        expected_version=1,
        expected_hash=h,
        report_roteiro_id=spec.roteiro_id,
        report_version=1,
        report_hash=h,
        report_outcome=ExecutionOutcome.FALHA,
    )
    assert promoted is False
    assert state == TrustState.REVISADO

    # Sucesso com hash igual -> promove
    state, promoted, _ = evaluate_execution_promotion(
        current_state=TrustState.REVISADO,
        expected_roteiro_id=spec.roteiro_id,
        expected_version=1,
        expected_hash=h,
        report_roteiro_id=spec.roteiro_id,
        report_version=1,
        report_hash=h,
        report_outcome=ExecutionOutcome.SUCESSO,
    )
    assert promoted is True
    assert state == TrustState.VALIDADO_EM_EXECUCAO


def test_exported_schemas_match_current_models() -> None:
    schemas_dir = Path(__file__).resolve().parents[1] / "schemas"
    roteiro_file = schemas_dir / "roteiro.v1.schema.json"
    relatorio_file = schemas_dir / "relatorio.v1.schema.json"

    assert roteiro_file.is_file()
    assert relatorio_file.is_file()
    assert json.loads(roteiro_file.read_text(encoding="utf-8")) == RoteiroSpec.model_json_schema()
    assert (
        json.loads(relatorio_file.read_text(encoding="utf-8"))
        == RelatorioExecucao.model_json_schema()
    )


def test_relatorio_execucao_validates_correctly() -> None:
    report = RelatorioExecucao(
        report_id="rep-2026-12-14-01",
        roteiro_id="pg-manutencao-bloat",
        roteiro_version=1,
        roteiro_hash="c" * 64,
        harness_name="ops-runner",
        harness_version="0.4.0",
        environment="homelab-debian12",
        steps_executed=[
            StepExecutionResult(
                step_id="checar-espaco",
                outcome=StepOutcome.EXECUTADO_OK,
                observed_output="42% livre",
                duration_seconds=1.2,
            )
        ],
        conclusao=ExecutionOutcome.SUCESSO,
    )
    assert report.schema_version == "relatorio.v1"
