"""Tool access for the agent: an MCP client scoped to one ticket.

The ticket id travels as an HTTP header set by this code, never by the model. The MCP server resolves it
to the ticket's customer and refuses any lookup outside that customer.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from refundguard_agent.llm import ToolSpec

READ_TOOLS = ("get_payment", "find_payments", "get_refund_history")


@dataclass
class ToolOutcome:
    tool: str
    args: dict[str, Any]
    ok: bool
    data: Any = None
    error: str | None = None
    latency_ms: int = 0

    def as_evidence(self) -> dict[str, Any]:
        out: dict[str, Any] = {"tool": self.tool, "args": self.args, "ok": self.ok}
        if self.ok:
            out["result"] = self.data
        else:
            out["error"] = self.error
        return out


class ToolBackend(Protocol):
    async def list_tools(self) -> list[ToolSpec]: ...

    async def call(self, name: str, args: dict[str, Any]) -> ToolOutcome: ...


class McpToolBackend:
    """Async context manager holding one MCP session for the duration of one agent run."""

    def __init__(self, url: str, token: str, ticket_id: str, timeout_s: float = 30):
        self.url = url
        self.token = token
        self.ticket_id = ticket_id
        self.timeout_s = timeout_s
        self._http: Any = None
        self._client: Any = None
        self._tools: list[ToolSpec] | None = None

    async def __aenter__(self) -> McpToolBackend:
        import httpx2
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        self._http = httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {self.token}", "X-Ticket-Id": self.ticket_id},
            timeout=httpx2.Timeout(self.timeout_s),
        )
        await self._http.__aenter__()
        self._client = Client(streamable_http_client(self.url, http_client=self._http))
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._client is not None:
            await self._client.__aexit__(*exc)
        if self._http is not None:
            await self._http.__aexit__(*exc)

    async def list_tools(self) -> list[ToolSpec]:
        if self._tools is None:
            listed = await self._client.list_tools()
            self._tools = [ToolSpec(t.name, t.description or "", t.input_schema) for t in listed.tools]
        return self._tools

    async def call(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        started = time.perf_counter()
        try:
            r = await self._client.call_tool(name, args)
        except Exception as e:  # transport failure: report it as a failed tool call, the graph decides
            return ToolOutcome(name, args, False, error=f"transport error: {type(e).__name__}",
                               latency_ms=int((time.perf_counter() - started) * 1000))
        latency = int((time.perf_counter() - started) * 1000)
        text = "".join(getattr(c, "text", "") for c in (r.content or []))
        if r.is_error:
            return ToolOutcome(name, args, False, error=text[:500] or "tool error", latency_ms=latency)
        data = r.structured_content
        if data is None:
            try:
                data = json.loads(text) if text else None
            except json.JSONDecodeError:
                data = text
        if isinstance(data, dict) and set(data) == {"result"}:
            data = data["result"]
        return ToolOutcome(name, args, True, data=data, latency_ms=latency)


@dataclass
class FakeToolBackend:
    """In-memory backend for tests: handlers keyed by tool name."""

    specs: list[ToolSpec]
    handlers: dict[str, Any]
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def list_tools(self) -> list[ToolSpec]:
        return self.specs

    async def call(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        self.calls.append((name, args))
        handler = self.handlers.get(name)
        if handler is None:
            return ToolOutcome(name, args, False, error=f"unknown tool {name}")
        try:
            return ToolOutcome(name, args, True, data=handler(**args))
        except Exception as e:  # mirrors the MCP server turning exceptions into tool errors
            return ToolOutcome(name, args, False, error=str(e))
