"""Máquina de estados de confiança e vínculo criptográfico com execução (PROJECT.md §14, §17)."""

from __future__ import annotations

from bookmark_memory.domain.enums import ExecutionOutcome, TrustState


class TrustTransitionError(ValueError):
    """Transição de estado de confiança proibida pelas invariantes do projeto."""


# Transições permitidas SEM relatório de execução externo.
# Note que VALIDADO_EM_EXECUCAO nunca aparece como destino aqui!
ALLOWED_MANUAL_TRANSITIONS: dict[TrustState, frozenset[TrustState]] = {
    TrustState.BRUTO: frozenset({TrustState.SINTETIZADO, TrustState.REVISADO, TrustState.OBSOLETO}),
    TrustState.SINTETIZADO: frozenset({TrustState.REVISADO, TrustState.OBSOLETO}),
    TrustState.REVISADO: frozenset({TrustState.REVISADO, TrustState.OBSOLETO}),
    TrustState.VALIDADO_EM_EXECUCAO: frozenset({TrustState.REVISADO, TrustState.OBSOLETO}),
    TrustState.OBSOLETO: frozenset({TrustState.REVISADO}),
}

VALIDATING_OUTCOMES = frozenset(
    {
        ExecutionOutcome.SUCESSO,
        ExecutionOutcome.SUCESSO_COM_DESVIOS,
    }
)


def validate_manual_trust_transition(current: TrustState, target: TrustState) -> TrustState:
    """Valida transição de estado iniciada internamente (sem relatório externo).

    Proíbe absolutamente promover qualquer item a `validado_em_execucao` sem relatório
    vindo do harness externo (PROJECT.md §14, §21).
    """
    if target == TrustState.VALIDADO_EM_EXECUCAO:
        raise TrustTransitionError(
            "Proibido promover diretamente para 'validado_em_execucao'. "
            "Apenas um relatório de execução externo com hash correspondente pode fazê-lo."
        )

    if target == current and current != TrustState.REVISADO:
        return current

    allowed = ALLOWED_MANUAL_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise TrustTransitionError(
            f"Transição de confiança inválida: {current.value!r} -> {target.value!r}."
        )
    return target


def initial_state_for_new_roteiro_version(authored_by_human: bool) -> TrustState:
    """Define estado inicial de uma nova versão de roteiro.

    Uma nova versão NUNCA herda `validado_em_execucao` (PROJECT.md §14).
    """
    return TrustState.REVISADO if authored_by_human else TrustState.SINTETIZADO


def evaluate_execution_promotion(
    *,
    current_state: TrustState,
    expected_roteiro_id: str,
    expected_version: int,
    expected_hash: str,
    report_roteiro_id: str,
    report_version: int,
    report_hash: str,
    report_outcome: ExecutionOutcome,
) -> tuple[TrustState, bool, str]:
    """Avalia se um relatório externo promove o roteiro para `validado_em_execucao`.

    Retorna `(novo_estado, foi_promovido, motivo)`.
    Não descarta o relatório em caso de divergência — o relatório é sempre anexado
    como evidência histórica, mas a promoção exige casamento exato de identidade + hash.
    """
    if report_roteiro_id != expected_roteiro_id:
        raise TrustTransitionError(
            f"Relatório refere roteiro {report_roteiro_id!r}, esperado {expected_roteiro_id!r}."
        )

    if report_version != expected_version:
        return (
            current_state,
            False,
            f"Relatório refere versão {report_version}, "
            f"diferente da versão alvo {expected_version}.",
        )

    if report_hash != expected_hash:
        return (
            current_state,
            False,
            "Hash do roteiro no relatório diverge do content_hash da versão registrada; "
            "promoção bloqueada para evitar validação de versão adulterada ou desatualizada.",
        )

    if current_state == TrustState.OBSOLETO:
        return (
            current_state,
            False,
            "Roteiro está marcado como obsoleto; relatório registrado sem promover confiança.",
        )

    if report_outcome in VALIDATING_OUTCOMES:
        return (
            TrustState.VALIDADO_EM_EXECUCAO,
            True,
            f"Relatório confirmado com hash idêntico e conclusão {report_outcome.value!r}.",
        )

    return (
        current_state,
        False,
        f"Execução encerrada com {report_outcome.value!r}; "
        f"estado mantido em {current_state.value!r}.",
    )
