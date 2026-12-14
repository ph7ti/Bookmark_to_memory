"""Enumerações canônicas do domínio Bookmark_to_memory.

Alinhadas estritamente com PROJECT.md v1.1.
"""

from __future__ import annotations

from enum import StrEnum


class TrustState(StrEnum):
    """Estados de confiança de sínteses e roteiros (PROJECT.md §14)."""

    BRUTO = "bruto"
    SINTETIZADO = "sintetizado"
    REVISADO = "revisado"
    VALIDADO_EM_EXECUCAO = "validado_em_execucao"
    OBSOLETO = "obsoleto"


class PrivacyClass(StrEnum):
    """Classes de privacidade por item (PROJECT.md §15)."""

    PUBLICO = "publico"
    AUTENTICADO = "autenticado"
    INTERNO = "interno"
    PESSOAL = "pessoal"


class CaptureStatus(StrEnum):
    """Estados explícitos de captura — nunca ausência silenciosa (PROJECT.md §10, §18)."""

    PENDENTE = "pendente"
    CAPTURADO = "capturado"
    PAYWALL = "paywall"
    LOGIN = "login"
    APENAS_JS = "apenas_js"
    BLOQUEIO = "bloqueio"
    MORTA = "morta"
    GRANDE_DEMAIS = "grande_demais"
    NAO_CAPTURAVEL = "nao_capturavel"
    ERRO_TEMPORARIO = "erro_temporario"


class CaptureMethod(StrEnum):
    """Método usado para produzir um snapshot imutável (PROJECT.md §10)."""

    HTTP_GET = "http_get"
    BROWSER_TAB_MANUAL = "browser_tab_manual"
    HTML_IMPORT = "html_import"


class ProviderTier(StrEnum):
    """Camadas de provedores de IA (PROJECT.md §12, §15)."""

    LOCAL = "local"
    REMOTO_PRIVADO = "remoto_privado"
    REMOTO_PUBLICO = "remoto_publico"


class UseCaseKind(StrEnum):
    """Quatro casos de uso válidos do produto (PROJECT.md §6, §18)."""

    CONSULTA = "consulta"
    DIAGNOSTICO = "diagnostico"
    MANUTENCAO = "manutencao"
    IMPLEMENTACAO = "implementacao"


class RoteiroUseCase(StrEnum):
    """Casos de uso que geram roteiros executáveis por harness externo."""

    DIAGNOSTICO = "diagnostico"
    MANUTENCAO = "manutencao"
    IMPLEMENTACAO = "implementacao"


class ExecutionOutcome(StrEnum):
    """Conclusão de um relatório de execução devolvido pelo harness (PROJECT.md §17)."""

    SUCESSO = "sucesso"
    SUCESSO_COM_DESVIOS = "sucesso_com_desvios"
    FALHA = "falha"
    ABORTADO = "abortado"


class StepOutcome(StrEnum):
    """Resultado individual de cada passo no relatório do harness."""

    EXECUTADO_OK = "executado_ok"
    EXECUTADO_COM_DESVIO = "executado_com_desvio"
    FALHOU = "falhou"
    PULADO = "pulado"
    REVERTIDO = "revertido"


class JobStatus(StrEnum):
    """Estados da fila de processamento com orçamento, pausa e retomada (PROJECT.md §9)."""

    PENDENTE = "pendente"
    EM_EXECUCAO = "em_execucao"
    PAUSADO = "pausado"
    CONCLUIDO = "concluido"
    FALHOU = "falhou"
    CANCELADO = "cancelado"


class SynthesisTargetType(StrEnum):
    """Alvo de uma síntese versionada."""

    BOOKMARK = "bookmark"
    DUPLICATE_GROUP = "duplicate_group"
    TOPIC = "topic"
