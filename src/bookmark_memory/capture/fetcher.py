"""Coletor HTTP sem cookies com detecção explícita de inacessibilidade (PROJECT.md §10)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from bookmark_memory.capture.robots import (
    DEFAULT_USER_AGENT,
    DomainRateLimiter,
    RobotsPolicy,
)
from bookmark_memory.domain.enums import CaptureMethod, CaptureStatus, PrivacyClass
from bookmark_memory.domain.privacy import can_auto_capture, is_login_url

DEFAULT_MAX_BYTES = 10 * 1024 * 1024  # 10 MiB

RELEVANT_HEADERS = frozenset(
    {
        "content-type",
        "content-language",
        "last-modified",
        "etag",
        "date",
        "cache-control",
        "x-robots-tag",
    }
)

_LOGIN_URL_RE = re.compile(
    r"/(login|signin|sign-in|log-in|auth/login|accounts/login|sso|session/new)(/|$|\?)",
    re.IGNORECASE,
)

_PAYWALL_MARKERS = (
    '"isaccessibleforfree":false',
    '"isaccessibleforfree": false',
    "paywall-overlay",
    "data-paywall",
    "metered-paywall",
    "subscribe to continue reading",
    "assine para continuar lendo",
    "conteudo exclusivo para assinantes",
    "conteúdo exclusivo para assinantes",
)

_ANTIBOT_MARKERS = (
    "cf-browser-verification",
    "challenge-platform",
    "just a moment...",
    "attention required! | cloudflare",
    "verify you are human",
    "access denied",
)

_JS_ONLY_NOSCRIPT_RE = re.compile(
    r"(enable javascript|javascript is required|ative o javascript|habilite o javascript|"
    r"needs javascript to run|you need to enable javascript)",
    re.IGNORECASE,
)

_LOGIN_TITLE_RE = re.compile(
    r"<(?:title|h1)[^>]*>[^<]*(sign\s*in|log\s*in|fazer\s+login|entrar|autentica[cç][aã]o|"
    r"single\s+sign-on|acessar\s+conta)[^<]*</(?:title|h1)>",
    re.IGNORECASE,
)

_SPA_ROOT_RE = re.compile(
    r'(<div\s+[^>]*id=["\'](?:root|app|__next|__nuxt)["\'][^>]*>\s*</div>|'
    r"<app-root[^>]*>\s*</app-root>|data-reactroot|ng-app=)",
    re.IGNORECASE,
)

_TAG_STRIP_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True, slots=True)
class FetchResult:
    """Resultado explícito de uma tentativa de captura HTTP."""

    status: CaptureStatus
    final_url: str
    http_status: int | None = None
    content_type: str = "application/octet-stream"
    headers: dict[str, str] | None = None
    raw_content: bytes | None = None
    capture_method: CaptureMethod = CaptureMethod.HTTP_GET
    reason: str = ""


def _visible_text_length(html: str) -> int:
    without_scripts = _TAG_STRIP_RE.sub(" ", html)
    plain = _HTML_TAG_RE.sub(" ", without_scripts)
    collapsed = " ".join(plain.split())
    return len(collapsed)


def _classify_html_body(final_url: str, body_text: str) -> tuple[CaptureStatus, str] | None:
    lowered = body_text.lower()
    visible_len = _visible_text_length(body_text)

    # 1. Bloqueio anti-bot mesmo retornando HTTP 200
    if visible_len < 600 and any(marker in lowered for marker in _ANTIBOT_MARKERS):
        return CaptureStatus.BLOQUEIO, "Página retornou desafio anti-bot ou acesso negado."

    # 2. Tela de login (redirecionou para /login ou host SSO ou formulário de senha)
    path = urlsplit(final_url).path
    has_password_input = 'type="password"' in lowered or "type='password'" in lowered
    if is_login_url(final_url) or (
        _LOGIN_URL_RE.search(path) and (has_password_input or visible_len < 1200)
    ):
        return CaptureStatus.LOGIN, f"URL final {final_url!r} redirecionou para fluxo de login."
    if has_password_input and visible_len < 600:
        return (
            CaptureStatus.LOGIN,
            "Página apresenta formulário de autenticação sem conteúdo aberto.",
        )
    if _LOGIN_TITLE_RE.search(body_text) and visible_len < 500:
        return (
            CaptureStatus.LOGIN,
            "Título/cabeçalho indica tela de login sem conteúdo aberto.",
        )

    # 3. Paywall explícito
    if any(marker in lowered for marker in _PAYWALL_MARKERS):
        return CaptureStatus.PAYWALL, "Marcadores explícitos de paywall detectados."

    # 4. Página apenas JavaScript (SPA vazia, noscript gate ou shell só com <title> + <script>)
    has_scripts = "<script" in lowered
    if visible_len < 120 and (
        _JS_ONLY_NOSCRIPT_RE.search(body_text)
        or _SPA_ROOT_RE.search(body_text)
        or (has_scripts and visible_len < 80)
    ):
        return (
            CaptureStatus.APENAS_JS,
            "Página exige renderização JavaScript (shell SPA vazio ou aviso noscript).",
        )

    return None


class SnapshotFetcher:
    """Coletor HTTP respeitoso e sem cookies para captura imutável de páginas."""

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        robots_policy: RobotsPolicy | None = None,
        rate_limiter: DomainRateLimiter | None = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
        timeout_seconds: float = 20.0,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self._owns_client = client is None
        self.user_agent = user_agent
        self.max_bytes = max_bytes
        self.robots_policy = robots_policy or RobotsPolicy(user_agent=user_agent)
        self.rate_limiter = rate_limiter or DomainRateLimiter(min_interval_seconds=1.0)
        self.client = client or httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=True,
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            },
        )

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> SnapshotFetcher:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def fetch(self, url: str, *, privacy_class: PrivacyClass) -> FetchResult:
        """Executa captura de uma URL retornando estado explícito ou bytes brutos imutáveis."""
        parts = urlsplit(url)
        if parts.scheme.lower() not in {"http", "https"}:
            return FetchResult(
                status=CaptureStatus.NAO_CAPTURAVEL,
                final_url=url,
                reason=f"Esquema {parts.scheme!r} não capturável por HTTP.",
            )

        if not can_auto_capture(privacy_class):
            explicit = (
                CaptureStatus.LOGIN
                if privacy_class == PrivacyClass.AUTENTICADO
                else CaptureStatus.NAO_CAPTURAVEL
            )
            return FetchResult(
                status=explicit,
                final_url=url,
                reason=(
                    f"Classe de privacidade {privacy_class.value!r} não permite captura automática."
                ),
            )

        host = (parts.hostname or "").lower()
        self.rate_limiter.wait_for_host(host)

        # Limpa quaisquer cookies antes de consultar robots e página (PROJECT.md §10)
        self.client.cookies.clear()

        if not self.robots_policy.can_fetch(url, self.client):
            return FetchResult(
                status=CaptureStatus.BLOQUEIO,
                final_url=url,
                reason="Captura bloqueada pela política de robots.txt do domínio.",
            )

        try:
            with self.client.stream("GET", url, headers={"User-Agent": self.user_agent}) as resp:
                final_url = str(resp.url)
                status_code = resp.status_code
                headers = {
                    k.lower(): v for k, v in resp.headers.items() if k.lower() in RELEVANT_HEADERS
                }
                content_type = headers.get("content-type", "application/octet-stream")

                if status_code == 401:
                    return FetchResult(
                        status=CaptureStatus.LOGIN,
                        final_url=final_url,
                        http_status=status_code,
                        content_type=content_type,
                        headers=headers,
                        reason="HTTP 401 Unauthorized.",
                    )
                if status_code == 402:
                    return FetchResult(
                        status=CaptureStatus.PAYWALL,
                        final_url=final_url,
                        http_status=status_code,
                        content_type=content_type,
                        headers=headers,
                        reason="HTTP 402 Payment Required.",
                    )
                if status_code in {403, 429, 451}:
                    return FetchResult(
                        status=CaptureStatus.BLOQUEIO,
                        final_url=final_url,
                        http_status=status_code,
                        content_type=content_type,
                        headers=headers,
                        reason=f"HTTP {status_code} bloqueio de acesso ou rate limit.",
                    )
                if status_code in {404, 410}:
                    return FetchResult(
                        status=CaptureStatus.MORTA,
                        final_url=final_url,
                        http_status=status_code,
                        content_type=content_type,
                        headers=headers,
                        reason=f"HTTP {status_code} página inexistente ou removida.",
                    )
                if status_code >= 500 or status_code >= 400:
                    return FetchResult(
                        status=CaptureStatus.ERRO_TEMPORARIO,
                        final_url=final_url,
                        http_status=status_code,
                        content_type=content_type,
                        headers=headers,
                        reason=f"HTTP {status_code} erro na resposta do servidor.",
                    )

                # Verifica Content-Length declarado antes de ler o corpo
                declared_len = resp.headers.get("content-length")
                if declared_len and declared_len.isdigit() and int(declared_len) > self.max_bytes:
                    return FetchResult(
                        status=CaptureStatus.GRANDE_DEMAIS,
                        final_url=final_url,
                        http_status=status_code,
                        content_type=content_type,
                        headers=headers,
                        reason=(
                            f"Content-Length ({declared_len} bytes) "
                            f"excede limite de {self.max_bytes}."
                        ),
                    )

                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_bytes():
                    total += len(chunk)
                    if total > self.max_bytes:
                        return FetchResult(
                            status=CaptureStatus.GRANDE_DEMAIS,
                            final_url=final_url,
                            http_status=status_code,
                            content_type=content_type,
                            headers=headers,
                            reason=f"Corpo da resposta excedeu limite de {self.max_bytes} bytes.",
                        )
                    chunks.append(chunk)

                raw_bytes = b"".join(chunks)

        except httpx.TimeoutException:
            return FetchResult(
                status=CaptureStatus.ERRO_TEMPORARIO,
                final_url=url,
                reason="Timeout na requisição HTTP.",
            )
        except httpx.ConnectError as exc:
            msg = str(exc).lower()
            if "name or service not known" in msg or "nodename nor servname" in msg or "dns" in msg:
                return FetchResult(
                    status=CaptureStatus.MORTA,
                    final_url=url,
                    reason=f"Falha de resolução DNS: {exc}",
                )
            return FetchResult(
                status=CaptureStatus.ERRO_TEMPORARIO,
                final_url=url,
                reason=f"Erro de conexão: {exc}",
            )
        except httpx.HTTPError as exc:
            return FetchResult(
                status=CaptureStatus.ERRO_TEMPORARIO,
                final_url=url,
                reason=f"Erro HTTP: {exc}",
            )

        # Inspeciona corpo HTML para detectar login, paywall, anti-bot ou SPA JS-only
        if "html" in content_type.lower() or raw_bytes[:512].lstrip().startswith((b"<", b"<!")):
            decoded = raw_bytes.decode("utf-8", errors="replace")
            special = _classify_html_body(final_url, decoded)
            if special is not None:
                special_status, special_reason = special
                return FetchResult(
                    status=special_status,
                    final_url=final_url,
                    http_status=status_code,
                    content_type=content_type,
                    headers=headers,
                    raw_content=None,
                    reason=special_reason,
                )

        return FetchResult(
            status=CaptureStatus.CAPTURADO,
            final_url=final_url,
            http_status=status_code,
            content_type=content_type,
            headers=headers,
            raw_content=raw_bytes,
            capture_method=CaptureMethod.HTTP_GET,
            reason="Snapshot capturado com sucesso.",
        )
