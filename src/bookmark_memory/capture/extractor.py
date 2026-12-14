"""Extração de texto, metadados, links canônicos e SimHash a partir de snapshots imutáveis.

Regra de PROJECT.md §8: a extração é sempre derivada do snapshot armazenado no CAS,
nunca do site em tempo real.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urljoin

import trafilatura
from lxml import html as lxml_html

EXTRACTOR_VERSION = "trafilatura-2.4-v1"

_WORD_RE = re.compile(r"[a-z0-9_+#.-]{2,}", re.IGNORECASE)

_TECH_PATTERNS: dict[str, re.Pattern[str]] = {
    "postgresql": re.compile(r"\b(postgresql|postgres|psql|pg_repack)\b", re.IGNORECASE),
    "sqlite": re.compile(r"\b(sqlite|sqlite3|fts5)\b", re.IGNORECASE),
    "docker": re.compile(r"\b(docker|dockerfile|docker-compose|containerd)\b", re.IGNORECASE),
    "kubernetes": re.compile(r"\b(kubernetes|k8s|kubectl|helm)\b", re.IGNORECASE),
    "systemd": re.compile(r"\b(systemd|systemctl|journalctl)\b", re.IGNORECASE),
    "nginx": re.compile(r"\bnginx\b", re.IGNORECASE),
    "linux": re.compile(r"\b(linux|debian|ubuntu|arch linux|kernel)\b", re.IGNORECASE),
    "python": re.compile(r"\b(python|pydantic|fastapi|pytest|pip)\b", re.IGNORECASE),
    "wireguard": re.compile(r"\bwireguard\b", re.IGNORECASE),
    "ansible": re.compile(r"\bansible\b", re.IGNORECASE),
    "terraform": re.compile(r"\bterraform\b", re.IGNORECASE),
    "redis": re.compile(r"\bredis\b", re.IGNORECASE),
    "git": re.compile(r"\bgit\b", re.IGNORECASE),
    "prometheus": re.compile(r"\bprometheus\b", re.IGNORECASE),
    "grafana": re.compile(r"\bgrafana\b", re.IGNORECASE),
    "ssh": re.compile(r"\b(openssh|sshd|ssh)\b", re.IGNORECASE),
    "dns": re.compile(r"\b(dns|resolvectl|bind9|unbound|coredns)\b", re.IGNORECASE),
}


@dataclass(frozen=True, slots=True)
class ExtractedContent:
    """Resultado estruturado derivado de um snapshot imutável."""

    extractor_version: str
    clean_text: str
    text_sha256: str
    simhash: str
    title: str | None
    author: str | None
    published_at: str | None
    canonical_url: str | None
    alternate_urls: list[str]
    detected_tech: list[str]
    word_count: int


def normalize_text_for_hashing(text: str) -> str:
    """Normaliza texto limpo para hash exato estável entre espaços e capitalização."""
    tokens = _WORD_RE.findall(text.lower())
    return " ".join(tokens)


def compute_simhash(text: str) -> str:
    """Calcula assinatura SimHash de 64 bits sobre 3-gramas de palavras (16 hex chars).

    100% determinístico e independente de IA para detecção de quase-duplicatas (PROJECT.md §11).
    """
    tokens = _WORD_RE.findall(text.lower())
    if not tokens:
        return "0" * 16

    if len(tokens) >= 3:
        shingles = [f"{tokens[i]} {tokens[i + 1]} {tokens[i + 2]}" for i in range(len(tokens) - 2)]
    else:
        shingles = tokens

    weights = [0] * 64
    for shingle in shingles:
        digest = hashlib.blake2b(shingle.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        for bit in range(64):
            if (value >> bit) & 1:
                weights[bit] += 1
            else:
                weights[bit] -= 1

    fingerprint = 0
    for bit in range(64):
        if weights[bit] >= 0:
            fingerprint |= 1 << bit

    return f"{fingerprint:016x}"


def hamming_distance(simhash_a: str, simhash_b: str) -> int:
    """Distância de Hamming (número de bits diferentes) entre dois SimHashes de 64 bits."""
    a = int(simhash_a, 16)
    b = int(simhash_b, 16)
    return (a ^ b).bit_count()


def _extract_links_and_fallback_title(
    html_text: str, base_url: str
) -> tuple[str | None, list[str], str | None, str]:
    canonical_url: str | None = None
    alternates: list[str] = []
    title: str | None = None
    fallback_text = ""

    try:
        doc = lxml_html.fromstring(html_text)
    except Exception:
        return None, [], None, ""

    title_els = doc.xpath("//title/text()")
    if title_els:
        title = " ".join(str(title_els[0]).split()).strip() or None

    for el in doc.xpath("//link[@rel and @href]"):
        rel_tokens = {tok.lower() for tok in str(el.get("rel", "")).split()}
        href = str(el.get("href", "")).strip()
        if not href:
            continue
        resolved = urljoin(base_url, href)
        if "canonical" in rel_tokens and canonical_url is None:
            canonical_url = resolved
        elif "alternate" in rel_tokens:
            href_type = str(el.get("type", "")).lower()
            if "rss" not in href_type and "atom" not in href_type and resolved not in alternates:
                alternates.append(resolved)

    # Texto fallback caso trafilatura descarte página curta
    for bad in doc.xpath("//script | //style | //noscript"):
        parent = bad.getparent()
        if parent is not None:
            parent.remove(bad)
    fallback_text = " ".join(doc.text_content().split())

    return canonical_url, alternates, title, fallback_text


def detect_technologies(title: str | None, text: str) -> list[str]:
    combined = f"{title or ''}\n{text}"
    found = [tech for tech, pattern in _TECH_PATTERNS.items() if pattern.search(combined)]
    return sorted(found)


def extract_from_html(raw_content: bytes, *, source_url: str) -> ExtractedContent:
    """Extrai texto limpo, metadados, links canônicos e assinaturas a partir de bytes brutos."""
    html_text = raw_content.decode("utf-8", errors="replace")
    canonical_url, alternate_urls, fallback_title, fallback_text = (
        _extract_links_and_fallback_title(html_text, source_url)
    )

    bare = trafilatura.bare_extraction(
        html_text,
        url=source_url,
        include_comments=False,
        include_tables=True,
        with_metadata=True,
    )

    clean_text = ""
    title: str | None = None
    author: str | None = None
    published_at: str | None = None

    if bare is not None:
        clean_text = (bare.text or "").strip()
        title = (bare.title or "").strip() or None
        author = (bare.author or "").strip() or None
        published_at = (bare.date or "").strip() or None

    if not clean_text:
        clean_text = fallback_text
    if not title:
        title = fallback_title

    normalized_for_hash = normalize_text_for_hashing(clean_text)
    text_sha256 = hashlib.sha256(normalized_for_hash.encode("utf-8")).hexdigest()
    simhash = compute_simhash(clean_text)
    word_count = len(normalized_for_hash.split()) if normalized_for_hash else 0
    detected_tech = detect_technologies(title, clean_text)

    return ExtractedContent(
        extractor_version=EXTRACTOR_VERSION,
        clean_text=clean_text,
        text_sha256=text_sha256,
        simhash=simhash,
        title=title,
        author=author,
        published_at=published_at,
        canonical_url=canonical_url,
        alternate_urls=alternate_urls,
        detected_tech=detected_tech,
        word_count=word_count,
    )
