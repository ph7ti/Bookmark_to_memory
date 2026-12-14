"""Política de acesso: respeito a `robots.txt` e rate-limiting por domínio (PROJECT.md §10)."""

from __future__ import annotations

import time
from collections.abc import Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

DEFAULT_USER_AGENT = "BookmarkToMemoryBot/0.1 (+personal-local-archive)"


class DomainRateLimiter:
    """Limita a frequência de requisições por host para não sobrecarregar sites."""

    def __init__(
        self,
        min_interval_seconds: float = 1.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.min_interval_seconds = max(0.0, min_interval_seconds)
        self._clock = clock
        self._sleeper = sleeper
        self._last_request_by_host: dict[str, float] = {}

    def wait_for_host(self, host: str) -> float:
        """Aguarda se necessário para respeitar o intervalo mínimo do host. Retorna espera."""
        key = host.lower()
        now = self._clock()
        last = self._last_request_by_host.get(key)
        waited = 0.0
        if last is not None and self.min_interval_seconds > 0:
            elapsed = now - last
            remaining = self.min_interval_seconds - elapsed
            if remaining > 0:
                self._sleeper(remaining)
                waited = remaining
                now = self._clock()
        self._last_request_by_host[key] = now
        return waited


class RobotsPolicy:
    """Consulta e faz cache de `robots.txt` por origem, com suporte a exceções explícitas."""

    def __init__(
        self,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        respect_robots: bool = True,
        allowed_exception_domains: set[str] | None = None,
    ) -> None:
        self.user_agent = user_agent
        self.respect_robots = respect_robots
        self.allowed_exception_domains = {
            d.lower().lstrip(".") for d in (allowed_exception_domains or set())
        }
        self._cache: dict[str, RobotFileParser | None] = {}

    def _is_exception(self, host: str) -> bool:
        lowered = host.lower()
        return any(
            lowered == domain or lowered.endswith(f".{domain}")
            for domain in self.allowed_exception_domains
        )

    def can_fetch(self, url: str, client: httpx.Client) -> bool:
        if not self.respect_robots:
            return True

        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if not host or self._is_exception(host):
            return True

        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._cache:
            robots_url = f"{origin}/robots.txt"
            parser: RobotFileParser | None = None
            try:
                resp = client.get(robots_url, follow_redirects=True)
                if resp.status_code == 200:
                    rp = RobotFileParser()
                    rp.set_url(robots_url)
                    rp.parse(resp.text.splitlines())
                    parser = rp
                elif resp.status_code in {401, 403}:
                    # Sem acesso ao robots.txt: postura conservadora de bloqueio
                    rp = RobotFileParser()
                    rp.set_url(robots_url)
                    rp.parse(["User-agent: *", "Disallow: /"])
                    parser = rp
            except httpx.HTTPError:
                parser = None
            self._cache[origin] = parser

        cached = self._cache[origin]
        if cached is None:
            return True
        return cached.can_fetch(self.user_agent, url)
