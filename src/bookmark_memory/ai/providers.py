"""Provedores de IA compatíveis com API OpenAI (llama.cpp, Ollama, LM Studio e remotos).

Chaves de API nunca são gravadas no banco nem na extensão; vivem apenas em configuração
local ou variáveis de ambiente (PROJECT.md §5, §12, §18).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from bookmark_memory.domain.enums import ProviderTier

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    """Configuração de um provedor/modelo para uma operação específica."""

    name: str
    tier: ProviderTier
    base_url: str
    model: str
    api_key: str = ""
    quantization: str | None = None
    timeout_seconds: float = 120.0
    cost_per_1m_input_usd: float = 0.0
    cost_per_1m_output_usd: float = 0.0

    def estimate_cost_usd(self, input_tokens: int, output_tokens: int) -> float:
        return (input_tokens / 1_000_000.0) * self.cost_per_1m_input_usd + (
            output_tokens / 1_000_000.0
        ) * self.cost_per_1m_output_usd


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """Resposta estruturada de uma chamada de chat completion."""

    raw_text: str
    cleaned_text: str
    parsed_json: dict[str, Any] | None
    input_tokens: int
    output_tokens: int
    latency_ms: float
    estimated_cost_usd: float
    model_used: str


def extract_json_object(raw_text: str) -> tuple[str, dict[str, Any] | None]:
    """Remove blocos `<think>` e extrai o primeiro objeto JSON válido da resposta."""
    without_think = _THINK_BLOCK_RE.sub("", raw_text).strip()

    candidates: list[str] = [without_think]
    for match in _CODE_FENCE_RE.finditer(without_think):
        candidates.append(match.group(1).strip())

    # Tenta recorte do primeiro '{' ao último '}'
    first_brace = without_think.find("{")
    last_brace = without_think.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(without_think[first_brace : last_brace + 1])

    for candidate in candidates:
        if not candidate:
            continue
        try:
            loaded = json.loads(candidate)
            if isinstance(loaded, dict):
                return without_think, loaded
        except json.JSONDecodeError:
            continue

    return without_think, None


class OpenAICompatibleProvider:
    """Cliente HTTP síncrono para qualquer endpoint compatível com `/v1/chat/completions`."""

    def __init__(
        self,
        config: ProviderConfig,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self.config = config
        self._owns_client = client is None
        headers = {"Content-Type": "application/json"}
        if config.api_key:
            headers["Authorization"] = f"Bearer {config.api_key}"
        self.client = client or httpx.Client(
            base_url=config.base_url.rstrip("/"),
            headers=headers,
            timeout=config.timeout_seconds,
        )

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> OpenAICompatibleProvider:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def list_models(self) -> list[dict[str, Any]]:
        """Consulta `GET /models` no servidor compatível com OpenAI."""
        resp = self.client.get("/models")
        resp.raise_for_status()
        payload = resp.json()
        return list(payload.get("data", []))

    def chat_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 1024,
        use_response_format: bool = True,
    ) -> LLMResponse:
        """Executa chat completion solicitando saída JSON estruturada."""
        body: dict[str, Any] = {
            "model": self.config.model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if use_response_format:
            body["response_format"] = {"type": "json_object"}

        t0 = time.perf_counter()
        resp = self.client.post("/chat/completions", json=body)
        # Alguns runtimes/modelos rejeitam response_format; tenta novamente sem ele
        if resp.status_code == 400 and use_response_format:
            body.pop("response_format", None)
            resp = self.client.post("/chat/completions", json=body)
        resp.raise_for_status()
        latency_ms = (time.perf_counter() - t0) * 1000.0

        data = resp.json()
        choices = data.get("choices") or []
        message = choices[0].get("message", {}) if choices else {}
        raw_text = str(message.get("content") or "")
        # Alguns modelos thinking no llama.cpp (--jinja) colocam saída parcial em reasoning_content
        if not raw_text.strip() and message.get("reasoning_content"):
            raw_text = str(message.get("reasoning_content") or "")
        usage = data.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or 0)
        model_used = str(data.get("model") or self.config.model)

        cleaned, parsed = extract_json_object(raw_text)
        cost = self.config.estimate_cost_usd(in_tok, out_tok)

        return LLMResponse(
            raw_text=raw_text,
            cleaned_text=cleaned,
            parsed_json=parsed,
            input_tokens=in_tok,
            output_tokens=out_tok,
            latency_ms=latency_ms,
            estimated_cost_usd=cost,
            model_used=model_used,
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Solicita embeddings via `POST /embeddings`."""
        resp = self.client.post(
            "/embeddings",
            json={"model": self.config.model, "input": texts},
        )
        resp.raise_for_status()
        data = resp.json().get("data") or []
        ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
        return [[float(v) for v in item["embedding"]] for item in ordered]


def list_available_models(
    base_url: str,
    *,
    api_key: str = "",
    timeout_seconds: float = 10.0,
    client: httpx.Client | None = None,
) -> list[str]:
    """Consulta `GET /models` em um servidor OpenAI-compatible (llama.cpp, Ollama, etc.)."""
    clean_url = base_url.strip().rstrip("/")
    if not clean_url:
        raise ValueError("Informe a Base URL do servidor de IA.")

    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    owns_client = client is None
    http = client or httpx.Client(base_url=clean_url, headers=headers, timeout=timeout_seconds)
    try:
        resp = http.get("/models", headers=headers if not owns_client else None)
        resp.raise_for_status()
        payload = resp.json()
    finally:
        if owns_client:
            http.close()

    raw_items: list[Any] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            raw_items = payload["data"]
        elif isinstance(payload.get("models"), list):
            raw_items = payload["models"]
    elif isinstance(payload, list):
        raw_items = payload

    seen: set[str] = set()
    models: list[str] = []
    for item in raw_items:
        model_id = ""
        if isinstance(item, str):
            model_id = item.strip()
        elif isinstance(item, dict):
            model_id = str(item.get("id") or item.get("name") or item.get("model") or "").strip()
        if model_id and model_id not in seen:
            seen.add(model_id)
            models.append(model_id)
    return models
