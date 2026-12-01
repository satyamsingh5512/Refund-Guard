"""One small interface over the LLM providers, so the eval can run the same agent on each.

Each node in the graph makes exactly one single-turn call, so the interface only needs:
system prompt + one user message (+ optional tools, or JSON mode) -> text and/or tool calls + token counts.
Providers are called over plain HTTP to keep dependencies and version churn small.
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResult:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""


class LLMError(RuntimeError):
    pass


class LLMClient(Protocol):
    provider: str
    model: str

    async def complete(self, system: str, user: str, *, tools: list[ToolSpec] | None = None,
                       json_mode: bool = False, max_tokens: int = 1024) -> LLMResult: ...


def _clean_schema(schema: dict[str, Any], drop: tuple[str, ...]) -> dict[str, Any]:
    """Remove JSON-schema keys some providers reject (Gemini rejects `title`, `additionalProperties`)."""
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in drop:
            continue
        if isinstance(v, dict):
            out[k] = _clean_schema(v, drop)
        elif isinstance(v, list):
            out[k] = [_clean_schema(x, drop) if isinstance(x, dict) else x for x in v]
        else:
            out[k] = v
    return out


class AnthropicClient:
    provider = "anthropic"

    def __init__(self, model: str, api_key: str, base_url: str = "https://api.anthropic.com", timeout: float = 60):
        self.model = model
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout, headers={
            "x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"})

    async def complete(self, system: str, user: str, *, tools: list[ToolSpec] | None = None,
                       json_mode: bool = False, max_tokens: int = 1024) -> LLMResult:
        body: dict[str, Any] = {
            "model": self.model, "max_tokens": max_tokens, "temperature": 0, "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if tools:
            body["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                             for t in tools]
        r = await self._http.post("/v1/messages", json=body)
        if r.status_code >= 400:
            raise LLMError(f"anthropic {r.status_code}: {r.text[:300]}")
        data = r.json()
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        calls = [ToolCall(b["id"], b["name"], b.get("input") or {})
                 for b in data.get("content", []) if b.get("type") == "tool_use"]
        usage = data.get("usage", {})
        return LLMResult(text, calls, usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                         data.get("model", self.model))


class GeminiClient:
    provider = "gemini"

    def __init__(self, model: str, api_key: str,
                 base_url: str = "https://generativelanguage.googleapis.com", timeout: float = 60):
        self.model = model
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout,
                                       headers={"x-goog-api-key": api_key, "content-type": "application/json"})

    async def complete(self, system: str, user: str, *, tools: list[ToolSpec] | None = None,
                       json_mode: bool = False, max_tokens: int = 1024) -> LLMResult:
        config: dict[str, Any] = {"temperature": 0, "maxOutputTokens": max_tokens}
        if json_mode:
            config["responseMimeType"] = "application/json"
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": config,
        }
        if tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t.name, "description": t.description,
                 "parameters": _clean_schema(t.parameters, ("title", "additionalProperties", "$schema"))}
                for t in tools]}]
        r = await self._http.post(f"/v1beta/models/{self.model}:generateContent", json=body)
        if r.status_code >= 400:
            raise LLMError(f"gemini {r.status_code}: {r.text[:300]}")
        data = r.json()
        parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if "text" in p)
        calls = [ToolCall(f"call_{i}", p["functionCall"]["name"], p["functionCall"].get("args") or {})
                 for i, p in enumerate(parts) if "functionCall" in p]
        usage = data.get("usageMetadata", {})
        return LLMResult(text, calls, usage.get("promptTokenCount", 0), usage.get("candidatesTokenCount", 0),
                         self.model)


class OllamaClient:
    """Local models through Ollama. Free, so it is the default for development."""

    provider = "ollama"

    def __init__(self, model: str, base_url: str = "http://localhost:11434", timeout: float = 180):
        self.model = model
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout)

    async def complete(self, system: str, user: str, *, tools: list[ToolSpec] | None = None,
                       json_mode: bool = False, max_tokens: int = 1024) -> LLMResult:
        body: dict[str, Any] = {
            "model": self.model, "stream": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"temperature": 0, "num_predict": max_tokens},
        }
        # Reasoning models (qwen3, deepseek-r1) think by default; that multiplies latency on a CPU.
        if os.environ.get("OLLAMA_THINK", "false").lower() != "true":
            body["think"] = False
        if tools:
            body["tools"] = [{"type": "function", "function": {
                "name": t.name, "description": t.description, "parameters": t.parameters}} for t in tools]
        if json_mode:
            body["format"] = "json"
        r = await self._http.post("/api/chat", json=body)
        if r.status_code >= 400:
            raise LLMError(f"ollama {r.status_code}: {r.text[:300]}")
        data = r.json()
        msg = data.get("message", {})
        calls = []
        for c in msg.get("tool_calls") or []:
            fn = c.get("function", {})
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            calls.append(ToolCall(c.get("id") or f"call_{uuid.uuid4().hex[:8]}", fn.get("name", ""), args))
        return LLMResult(msg.get("content", ""), calls, data.get("prompt_eval_count", 0),
                         data.get("eval_count", 0), self.model)


def make_client(provider: str | None = None, model: str | None = None) -> LLMClient:
    """Build a client from LLM_PROVIDER / LLM_MODEL (and the provider's key) in the environment."""
    provider = (provider or os.environ.get("LLM_PROVIDER", "ollama")).lower()
    model = model or os.environ.get("LLM_MODEL") or ""
    if provider in ("anthropic", "gemini") and not model:
        raise LLMError(f"set LLM_MODEL to a {provider} model id (see config/pricing.yml)")
    if provider == "anthropic":
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise LLMError("ANTHROPIC_API_KEY is not set")
        return AnthropicClient(model, key)
    if provider == "gemini":
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise LLMError("GEMINI_API_KEY is not set")
        return GeminiClient(model, key)
    if provider == "ollama":
        return OllamaClient(model or "qwen3:8b", os.environ.get("OLLAMA_URL", "http://localhost:11434"))
    if provider == "stub":
        from refundguard_agent.stub import StubClient

        return StubClient()
    raise LLMError(f"unknown LLM_PROVIDER {provider!r}")
