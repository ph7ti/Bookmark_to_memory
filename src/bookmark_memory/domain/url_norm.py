"""Normalização determinística de URLs (PROJECT.md §11)."""

from __future__ import annotations

import hashlib
import posixpath
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Parâmetros conhecidos de rastreamento removidos na normalização.
TRACKING_PARAM_EXACT = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "gbraid",
        "wbraid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "igsh",
        "si",
        "spm",
        "yclid",
        "mkt_tok",
        "_hsenc",
        "_hsmi",
        "hsctatracking",
        "ref",
        "ref_src",
        "ref_url",
        "source",
        "s",
        "amp",
        "outputtype",
    }
)

TRACKING_PARAM_PREFIXES = (
    "utm_",
    "hsa_",
    "oly_",
    "vero_",
    "pk_",
    "mtm_",
    "icid",
)

NON_HTTP_SCHEMES = frozenset(
    {
        "file",
        "chrome",
        "chrome-extension",
        "edge",
        "about",
        "javascript",
        "data",
        "blob",
        "moz-extension",
        "brave",
        "vivaldi",
        "opera",
        "mailto",
        "tel",
        "view-source",
    }
)


@dataclass(frozen=True, slots=True)
class NormalizedURL:
    """Resultado da normalização de URL com chave canônica determinística."""

    original_url: str
    normalized_url: str
    canonical_key: str
    scheme: str
    host: str
    was_amp_variant: bool = False


def _is_tracking_param(key: str) -> bool:
    lowered = key.lower()
    if lowered in TRACKING_PARAM_EXACT:
        return True
    return any(lowered.startswith(prefix) for prefix in TRACKING_PARAM_PREFIXES)


def _normalize_path(path: str) -> tuple[str, bool]:
    if not path:
        return "/", False

    # Normaliza segmentos redundantes (/a/b/../c -> /a/c) sem perder barra inicial.
    had_leading_slash = path.startswith("/")
    collapsed = posixpath.normpath(path)
    if collapsed == ".":
        collapsed = "/"
    elif had_leading_slash and not collapsed.startswith("/"):
        collapsed = "/" + collapsed

    was_amp = False
    # Remove sufixo AMP comum (/artigo/amp ou /artigo/amp/)
    if collapsed.endswith("/amp") and len(collapsed) > 4:
        collapsed = collapsed[:-4] or "/"
        was_amp = True
    elif collapsed.endswith(".amp"):
        collapsed = collapsed[:-4] or "/"
        was_amp = True

    # Remove barra final exceto na raiz
    if collapsed != "/" and collapsed.endswith("/"):
        collapsed = collapsed.rstrip("/")

    return collapsed, was_amp


def _normalize_host(hostname: str) -> tuple[str, bool]:
    host = hostname.strip().lower().rstrip(".")
    was_amp = False

    if host.startswith("www.") and len(host) > 4:
        host = host[4:]

    if host.startswith("amp.") and len(host) > 4:
        host = host[4:]
        was_amp = True
    elif host.startswith("m.") and len(host) > 2:
        host = host[2:]

    return host, was_amp


def normalize_url(raw_url: str) -> NormalizedURL:
    """Normaliza uma URL removendo rastreadores, fragmentos, portas padrão e variações triviais."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("URL não pode ser vazia.")

    parts = urlsplit(cleaned)
    scheme = parts.scheme.lower()

    if not scheme:
        raise ValueError(f"URL sem esquema explícito: {raw_url!r}")

    if scheme not in {"http", "https"}:
        # Preserva URLs não-HTTP de forma determinística (ex.: chrome://, file://)
        normalized = urlunsplit((scheme, parts.netloc.lower(), parts.path, parts.query, ""))
        canonical_key = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return NormalizedURL(
            original_url=raw_url,
            normalized_url=normalized,
            canonical_key=canonical_key,
            scheme=scheme,
            host=(parts.hostname or "").lower(),
            was_amp_variant=False,
        )

    raw_host = parts.hostname or ""
    if not raw_host:
        raise ValueError(f"URL HTTP(S) sem host válido: {raw_url!r}")

    host, amp_host = _normalize_host(raw_host)

    # Formata IPv6 com colchetes quando necessário
    formatted_host = f"[{host}]" if ":" in host else host

    port = parts.port
    include_port = port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    )
    netloc = f"{formatted_host}:{port}" if include_port else formatted_host

    path, amp_path = _normalize_path(parts.path)

    # Filtra parâmetros de rastreamento e ordena deterministicamente
    query_pairs = parse_qsl(parts.query, keep_blank_values=False)
    filtered_pairs = [(k, v) for k, v in query_pairs if not _is_tracking_param(k)]
    filtered_pairs.sort(key=lambda item: (item[0].lower(), item[1]))
    normalized_query = urlencode(filtered_pairs, doseq=True)

    # Fragmento é descartado (nunca identifica documento)
    normalized = urlunsplit((scheme, netloc, path, normalized_query, ""))
    canonical_key = hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    return NormalizedURL(
        original_url=raw_url,
        normalized_url=normalized,
        canonical_key=canonical_key,
        scheme=scheme,
        host=host,
        was_amp_variant=amp_host or amp_path,
    )
