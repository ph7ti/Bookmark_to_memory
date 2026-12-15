"""Testes de normalização de URL e política de privacidade (PROJECT.md §11, §15)."""

from __future__ import annotations

import pytest

from bookmark_memory.domain.enums import CaptureStatus, PrivacyClass, ProviderTier
from bookmark_memory.domain.privacy import (
    PrivacyOverride,
    PrivacyPolicyViolation,
    can_auto_capture,
    classify_url_privacy,
    enforce_privacy_policy,
)
from bookmark_memory.domain.url_norm import normalize_url


def test_normalize_url_strips_tracking_fragments_ports_and_amp() -> None:
    u1 = normalize_url(
        "HTTPS://WWW.Example.com:443/docs/postgres/amp/?utm_source=hn&b=2&fbclid=xyz&a=1#section-3"
    )
    u2 = normalize_url("https://example.com/docs/postgres/?a=1&b=2")
    u3 = normalize_url("https://amp.example.com/docs/postgres?b=2&a=1")

    assert u1.normalized_url == "https://example.com/docs/postgres?a=1&b=2"
    assert u1.normalized_url == u2.normalized_url == u3.normalized_url
    assert u1.canonical_key == u2.canonical_key == u3.canonical_key
    assert u1.was_amp_variant is True
    assert u3.was_amp_variant is True
    assert u2.was_amp_variant is False


def test_normalize_url_preserves_non_default_ports() -> None:
    norm = normalize_url("http://192.168.1.10:8080/dashboard/")
    assert norm.normalized_url == "http://192.168.1.10:8080/dashboard"


@pytest.mark.parametrize(
    ("url", "expected_privacy", "expected_capturable", "expected_status"),
    [
        (
            "https://postgresql.org/docs/current/",
            PrivacyClass.PUBLICO,
            True,
            CaptureStatus.PENDENTE,
        ),
        ("http://192.168.1.50:8006/", PrivacyClass.INTERNO, True, CaptureStatus.PENDENTE),
        ("http://10.0.0.5/metrics", PrivacyClass.INTERNO, True, CaptureStatus.PENDENTE),
        ("http://172.16.4.2/admin", PrivacyClass.INTERNO, True, CaptureStatus.PENDENTE),
        ("http://127.0.0.1:3000/status", PrivacyClass.INTERNO, True, CaptureStatus.PENDENTE),
        ("http://localhost:8080/api", PrivacyClass.INTERNO, True, CaptureStatus.PENDENTE),
        ("http://[::1]:9090/", PrivacyClass.INTERNO, True, CaptureStatus.PENDENTE),
        ("https://proxmox.home.arpa/", PrivacyClass.INTERNO, True, CaptureStatus.PENDENTE),
        ("https://wiki.internal/runbook", PrivacyClass.INTERNO, True, CaptureStatus.PENDENTE),
        ("http://nas/backups", PrivacyClass.INTERNO, True, CaptureStatus.PENDENTE),
        ("file:///home/user/notes.md", PrivacyClass.PESSOAL, False, CaptureStatus.NAO_CAPTURAVEL),
        ("chrome://settings/passwords", PrivacyClass.INTERNO, False, CaptureStatus.NAO_CAPTURAVEL),
        ("about:config", PrivacyClass.INTERNO, False, CaptureStatus.NAO_CAPTURAVEL),
        (
            "https://admin:secret@panel.example.com/",
            PrivacyClass.AUTENTICADO,
            False,
            CaptureStatus.LOGIN,
        ),
        (
            "https://rancher.interno.srmasset.com/login",
            PrivacyClass.AUTENTICADO,
            False,
            CaptureStatus.LOGIN,
        ),
        (
            "https://company.sharepoint.com/sites/TI/Shared%20Documents",
            PrivacyClass.AUTENTICADO,
            False,
            CaptureStatus.LOGIN,
        ),
        (
            "https://app.interno.empresa.com.br/status",
            PrivacyClass.INTERNO,
            True,
            CaptureStatus.PENDENTE,
        ),
    ],
)
def test_classify_url_privacy_deterministic(
    url: str,
    expected_privacy: PrivacyClass,
    expected_capturable: bool,
    expected_status: CaptureStatus,
) -> None:
    decision = classify_url_privacy(url)
    assert decision.privacy_class == expected_privacy
    assert decision.is_capturable is expected_capturable
    assert decision.initial_capture_status == expected_status


def test_auto_capture_rules() -> None:
    assert can_auto_capture(PrivacyClass.PUBLICO) is True
    assert can_auto_capture(PrivacyClass.INTERNO) is True
    assert can_auto_capture(PrivacyClass.AUTENTICADO) is False
    assert can_auto_capture(PrivacyClass.PESSOAL) is False


def test_privacy_router_hard_gate() -> None:
    # Público pode ir a provedor público
    assert enforce_privacy_policy([PrivacyClass.PUBLICO], ProviderTier.REMOTO_PUBLICO) is None

    # Interno e pessoal passam em local e remoto privado
    assert (
        enforce_privacy_policy([PrivacyClass.INTERNO, PrivacyClass.PESSOAL], ProviderTier.LOCAL)
        is None
    )
    assert (
        enforce_privacy_policy(
            [PrivacyClass.INTERNO, PrivacyClass.PESSOAL], ProviderTier.REMOTO_PRIVADO
        )
        is None
    )

    # Interno ou pessoal em provedor remoto público são bloqueados sem override
    with pytest.raises(PrivacyPolicyViolation):
        enforce_privacy_policy(
            [PrivacyClass.PUBLICO, PrivacyClass.INTERNO],
            ProviderTier.REMOTO_PUBLICO,
        )

    with pytest.raises(PrivacyPolicyViolation):
        enforce_privacy_policy(
            [PrivacyClass.PESSOAL],
            ProviderTier.REMOTO_PUBLICO,
        )

    # Override com approved_by_user=False ainda bloqueia
    denied = PrivacyOverride(
        approved_by_user=False,
        reason="Tentativa sem confirmação",
        operation_id="op-001",
    )
    with pytest.raises(PrivacyPolicyViolation):
        enforce_privacy_policy([PrivacyClass.INTERNO], ProviderTier.REMOTO_PUBLICO, override=denied)

    # Override explícito aprovado autoriza e é devolvido para gravar na proveniência
    approved = PrivacyOverride(
        approved_by_user=True,
        reason="Texto interno sanitizado manualmente antes do envio",
        operation_id="op-002",
    )
    used = enforce_privacy_policy(
        [PrivacyClass.INTERNO],
        ProviderTier.REMOTO_PUBLICO,
        override=approved,
    )
    assert used == approved
