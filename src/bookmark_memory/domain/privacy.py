"""Classificação determinística de privacidade e hard gate do roteador de IA (PROJECT.md §15)."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from bookmark_memory.domain.enums import CaptureStatus, PrivacyClass, ProviderTier
from bookmark_memory.domain.url_norm import NON_HTTP_SCHEMES

LOCAL_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
    }
)

LOCAL_TLD_SUFFIXES = (
    ".local",
    ".internal",
    ".lan",
    ".home",
    ".home.arpa",
    ".corp",
    ".intranet",
    ".localhost",
    ".localdomain",
    ".arpa",
    ".private",
    ".test",
)

INTERNAL_SUBDOMAIN_LABELS = frozenset({"interno", "internal", "intranet", "lan", "corp"})

LOGIN_HOST_EXACT = frozenset(
    {
        "login.microsoftonline.com",
        "login.live.com",
        "accounts.google.com",
        "signin.aws.amazon.com",
        "id.atlassian.com",
    }
)

LOGIN_HOST_SUFFIXES = (
    ".sharepoint.com",
    ".okta.com",
    ".auth0.com",
)

LOGIN_PATH_RE = re.compile(
    r"/(login|signin|sign-in|log-in|user/login|auth/login|accounts/login|"
    r"wp-login\.php|oauth2?/authorize|sso/login)(/|$|\?)",
    re.IGNORECASE,
)


class PrivacyPolicyViolation(PermissionError):
    """Violação de política de privacidade bloqueada pelo roteador de IA."""


class PrivacyOverride(BaseModel):
    """Consentimento explícito do usuário para envio excepcional a provedor remoto público."""

    approved_by_user: bool = Field(
        ...,
        description="Deve ser True para autorizar envio excepcional nesta operação.",
    )
    reason: str = Field(
        ...,
        min_length=5,
        description="Justificativa explícita registrada na proveniência.",
    )
    operation_id: str = Field(
        ...,
        min_length=3,
        description="Identificador único da operação autorizada (não vale globalmente).",
    )
    approved_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class PrivacyDecision:
    """Resultado da classificação determinística pré-captura de uma URL."""

    privacy_class: PrivacyClass
    is_capturable: bool
    initial_capture_status: CaptureStatus
    reason: str


def _is_internal_ip(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False

    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _is_internal_hostname(host: str) -> bool:
    lowered = host.strip().lower().rstrip(".")
    if not lowered:
        return True
    if lowered in LOCAL_HOSTNAMES:
        return True
    if _is_internal_ip(lowered):
        return True
    # Hostname sem ponto (ex.: proxmox, nas, intranet, router)
    if "." not in lowered:
        return True
    if any(lowered.endswith(suffix) for suffix in LOCAL_TLD_SUFFIXES):
        return True
    labels = lowered.split(".")
    return any(label in INTERNAL_SUBDOMAIN_LABELS for label in labels[:-1])


def is_login_url(raw_url: str) -> bool:
    """Detecta deterministicamente URLs de login/SSO que devem ser descartadas da captura."""
    parts = urlsplit(raw_url.strip())
    host = (parts.hostname or "").lower().rstrip(".")
    if host in LOGIN_HOST_EXACT or any(host.endswith(suf) for suf in LOGIN_HOST_SUFFIXES):
        return True
    return bool(LOGIN_PATH_RE.search(parts.path or ""))


def classify_url_privacy(raw_url: str) -> PrivacyDecision:
    """Classifica determinística e conservadoramente uma URL antes de qualquer captura."""
    cleaned = raw_url.strip()
    parts = urlsplit(cleaned)
    scheme = parts.scheme.lower()

    if scheme == "file":
        return PrivacyDecision(
            privacy_class=PrivacyClass.PESSOAL,
            is_capturable=False,
            initial_capture_status=CaptureStatus.NAO_CAPTURAVEL,
            reason="Esquema local file:// classificado como pessoal e não capturável por HTTP.",
        )

    if scheme in NON_HTTP_SCHEMES or scheme not in {"http", "https"}:
        return PrivacyDecision(
            privacy_class=PrivacyClass.INTERNO,
            is_capturable=False,
            initial_capture_status=CaptureStatus.NAO_CAPTURAVEL,
            reason=f"Esquema {scheme!r} não é capturável pelo coletor HTTP.",
        )

    host = (parts.hostname or "").lower()
    if not host:
        return PrivacyDecision(
            privacy_class=PrivacyClass.INTERNO,
            is_capturable=False,
            initial_capture_status=CaptureStatus.NAO_CAPTURAVEL,
            reason="URL HTTP(S) sem hostname válido.",
        )

    if parts.username or parts.password:
        return PrivacyDecision(
            privacy_class=PrivacyClass.AUTENTICADO,
            is_capturable=False,
            initial_capture_status=CaptureStatus.LOGIN,
            reason="URL contém credenciais embutidas; classificada como autenticado e bloqueada.",
        )

    if is_login_url(cleaned):
        return PrivacyDecision(
            privacy_class=PrivacyClass.AUTENTICADO,
            is_capturable=False,
            initial_capture_status=CaptureStatus.LOGIN,
            reason=f"URL identificada como página de login/autenticação ({host}{parts.path}).",
        )

    if _is_internal_hostname(host):
        return PrivacyDecision(
            privacy_class=PrivacyClass.INTERNO,
            is_capturable=True,
            initial_capture_status=CaptureStatus.PENDENTE,
            reason=f"Host {host!r} identificado como rede interna/local.",
        )

    return PrivacyDecision(
        privacy_class=PrivacyClass.PUBLICO,
        is_capturable=True,
        initial_capture_status=CaptureStatus.PENDENTE,
        reason=f"Host {host!r} identificado como público.",
    )


def can_auto_capture(privacy_class: PrivacyClass) -> bool:
    """Indica se o serviço local pode capturar automaticamente um item desta classe."""
    return privacy_class in {PrivacyClass.PUBLICO, PrivacyClass.INTERNO}


def enforce_privacy_policy(
    privacy_classes: Iterable[PrivacyClass],
    provider_tier: ProviderTier,
    override: PrivacyOverride | None = None,
) -> PrivacyOverride | None:
    """Hard gate do roteador de IA (PROJECT.md §15).

    - Provedores locais e remotos privados aceitam qualquer classe (respeitando captura).
    - Provedor remoto público só aceita `publico`, a menos que haja `PrivacyOverride`
      explícito aprovado pelo usuário para esta operação específica.

    Retorna o `PrivacyOverride` efetivamente utilizado (para gravar na proveniência) ou `None`.
    """
    classes = set(privacy_classes)
    if not classes:
        return None

    if provider_tier in {ProviderTier.LOCAL, ProviderTier.REMOTO_PRIVADO}:
        return None

    # provider_tier == ProviderTier.REMOTO_PUBLICO
    restricted = classes - {PrivacyClass.PUBLICO}
    if not restricted:
        return None

    if override is not None and override.approved_by_user:
        return override

    restricted_names = ", ".join(sorted(c.value for c in restricted))
    raise PrivacyPolicyViolation(
        f"Envio bloqueado para provedor remoto público: contexto contém itens com "
        f"privacidade [{restricted_names}]. Use provedor local/remoto privado ou "
        f"forneça PrivacyOverride explícito para esta operação."
    )
