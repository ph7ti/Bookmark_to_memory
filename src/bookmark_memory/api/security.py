"""Segurança da API local: assinatura HMAC-SHA256, anti-DNS rebinding e Origin (§22)."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import time
from pathlib import Path

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

ALLOWED_LOOPBACK_HOSTS_RE = re.compile(
    r"^(127\.0\.0\.1|localhost|\[::1\]|testserver)(:\d+)?$",
    re.IGNORECASE,
)

ALLOWED_ORIGINS_RE = re.compile(
    r"^(chrome-extension://[a-z]{32}|moz-extension://[a-f0-9-]+|"
    r"http://(127\.0\.0\.1|localhost)(:\d+)?)$",
    re.IGNORECASE,
)

HMAC_MAX_SKEW_SECONDS = 300


def _read_or_create_secret(path: Path, generator: object) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        existing = path.read_text(encoding="utf-8").strip()
        if len(existing) >= 24:
            return existing
    secret = generator()  # type: ignore[operator]
    path.write_text(secret + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return str(secret)


def load_or_create_local_token(data_dir: Path) -> str:
    """Lê ou gera token Bearer local (mantido para compatibilidade com CLI/harness)."""
    return _read_or_create_secret(
        Path(data_dir) / ".local_api_token",
        lambda: secrets.token_urlsafe(32),
    )


def load_or_create_signing_key(data_dir: Path) -> str:
    """Lê ou gera a chave HMAC-SHA256 compartilhada entre o app desktop e a extensão embutida."""
    return _read_or_create_secret(
        Path(data_dir) / ".app_signing_key",
        lambda: secrets.token_hex(32),
    )


def compute_request_signature(
    signing_key: str,
    *,
    method: str,
    path_and_query: str,
    timestamp: str,
    body: bytes = b"",
) -> str:
    """Calcula assinatura HMAC-SHA256 determinística sobre método, caminho, timestamp e corpo."""
    body_hash = hashlib.sha256(body).hexdigest()
    canonical = f"{method.upper()}\n{path_and_query}\n{timestamp}\n{body_hash}"
    return hmac.new(
        signing_key.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_hmac_signature(
    signing_key: str,
    *,
    method: str,
    path_and_query: str,
    timestamp: str | None,
    body: bytes,
    provided_signature: str | None,
    max_skew_seconds: int = HMAC_MAX_SKEW_SECONDS,
    now_epoch: float | None = None,
) -> bool:
    """Verifica assinatura HMAC-SHA256 com janela anti-replay de ±5 minutos."""
    if not signing_key or not timestamp or not provided_signature:
        return False
    try:
        ts_int = int(timestamp.strip())
    except ValueError:
        return False

    now = time.time() if now_epoch is None else now_epoch
    if abs(now - ts_int) > max_skew_seconds:
        return False

    expected = compute_request_signature(
        signing_key,
        method=method,
        path_and_query=path_and_query,
        timestamp=str(ts_int),
        body=body,
    )
    return hmac.compare_digest(expected, provided_signature.strip().lower())


def is_allowed_host(host_header: str | None, *, allow_lan: bool = False) -> bool:
    if not host_header:
        return False
    cleaned = host_header.strip()
    if ALLOWED_LOOPBACK_HOSTS_RE.match(cleaned):
        return True
    if not allow_lan:
        return False

    # Extrai host sem porta para validar IP privado RFC1918
    host_only = cleaned
    if host_only.startswith("["):
        end = host_only.find("]")
        host_only = host_only[1:end] if end != -1 else host_only
    elif ":" in host_only:
        host_only = host_only.rsplit(":", 1)[0]

    try:
        ip = ipaddress.ip_address(host_only)
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback)


def is_allowed_origin(origin_header: str | None) -> bool:
    if not origin_header:
        return True
    return bool(ALLOWED_ORIGINS_RE.match(origin_header.strip()))


class LocalSecurityMiddleware(BaseHTTPMiddleware):
    """Protege o serviço local contra DNS rebinding, origens externas e acesso não assinado.

    Aceita autenticação por:
    1. Assinatura HMAC-SHA256 compartilhada (`X-B2M-Timestamp` + `X-B2M-Signature`) — padrão
       da extensão embutida (zero token manual).
    2. `Authorization: Bearer <token>` — mantido para automação local e harness externo.
    """

    def __init__(
        self,
        app: object,
        *,
        api_token: str,
        signing_key: str = "",
        allow_lan: bool = False,
    ) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self.api_token = api_token
        self.signing_key = signing_key
        self.allow_lan = allow_lan

    async def dispatch(self, request: Request, call_next: object) -> Response:
        host = request.headers.get("host")
        if not is_allowed_host(host, allow_lan=self.allow_lan):
            return JSONResponse(
                status_code=403,
                content={"detail": "Host não permitido (proteção contra DNS rebinding)."},
            )

        origin = request.headers.get("origin")
        if not is_allowed_origin(origin):
            return JSONResponse(
                status_code=403,
                content={"detail": "Origin não permitido pelo serviço local."},
            )

        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(origin))

        if request.url.path != "/health":
            authenticated = False

            # 1. Verifica assinatura HMAC-SHA256 compartilhada
            ts = request.headers.get("x-b2m-timestamp")
            sig = request.headers.get("x-b2m-signature")
            if self.signing_key and ts and sig:
                body = await request.body()
                path_and_query = request.url.path
                if request.url.query:
                    path_and_query = f"{path_and_query}?{request.url.query}"
                authenticated = verify_hmac_signature(
                    self.signing_key,
                    method=request.method,
                    path_and_query=path_and_query,
                    timestamp=ts,
                    body=body,
                    provided_signature=sig,
                )

            # 2. Fallback para Bearer token (CLI / harness)
            if not authenticated and self.api_token:
                auth = request.headers.get("authorization", "")
                prefix = "Bearer "
                provided = auth[len(prefix) :].strip() if auth.startswith(prefix) else ""
                if provided and secrets.compare_digest(provided, self.api_token):
                    authenticated = True

            if not authenticated:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Assinatura HMAC ou token Bearer ausente/inválido."},
                    headers=_cors_headers(origin),
                )

        response: Response = await call_next(request)  # type: ignore[operator]
        for key, value in _cors_headers(origin).items():
            response.headers[key] = value
        return response


def _cors_headers(origin: str | None) -> dict[str, str]:
    if not origin or not is_allowed_origin(origin):
        return {}
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": (
            "Authorization, Content-Type, X-B2M-Timestamp, X-B2M-Signature"
        ),
        "Vary": "Origin",
    }
