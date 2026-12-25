"""Concrete backends: the payments service over HTTP, and pgvector for policy search."""
from __future__ import annotations

from typing import Any

import httpx
import psycopg

from refundguard_mcp.embeddings import Embedder, to_pgvector


class PaymentsHttp:
    """Calls the payments service with the MCP server's own service token.

    That token can read and store proposals; the payments service rejects it on POST /refunds.
    """

    def __init__(self, base_url: str, token: str, timeout: float = 10):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout,
                                       headers={"Authorization": f"Bearer {token}"})

    async def _get(self, path: str, **params: Any) -> dict[str, Any] | None:
        r = await self._http.get(path, params=params or None)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    async def get_ticket(self, ticket_id: str) -> dict[str, Any] | None:
        return await self._get(f"/tickets/{ticket_id}")

    async def get_payment(self, payment_id: str) -> dict[str, Any] | None:
        return await self._get(f"/payments/{payment_id}")

    async def customer_payments(self, customer_id: str, days: int) -> dict[str, Any]:
        return await self._get(f"/customers/{customer_id}/payments", days=days) or {"payments": []}

    async def customer_refunds(self, customer_id: str) -> dict[str, Any]:
        return await self._get(f"/customers/{customer_id}/refunds") or {"refunds": []}

    async def store_proposal(self, body: dict[str, Any]) -> dict[str, Any]:
        r = await self._http.post("/proposals", json=body)
        if r.status_code >= 400:
            raise RuntimeError(f"payments service rejected the proposal: {r.status_code} {r.text[:200]}")
        return {**r.json(), "created": r.status_code == 201}

    async def aclose(self) -> None:
        await self._http.aclose()


class PgVectorPolicy:
    """Reads policy_chunks with a read-only database role."""

    def __init__(self, dsn: str, embedder: Embedder):
        self.dsn = dsn
        self.embedder = embedder

    async def search(self, query: str, k: int) -> list[dict[str, Any]]:
        vec = to_pgvector(self.embedder.embed([query])[0])
        async with await psycopg.AsyncConnection.connect(self.dsn) as conn:
            cur = await conn.execute(
                "SELECT doc_name, anchor, heading, chunk_text, 1 - (embedding <=> %s::vector) AS score "
                "FROM policy_chunks WHERE embed_model = %s ORDER BY embedding <=> %s::vector LIMIT %s",
                (vec, self.embedder.name, vec, k))
            rows = await cur.fetchall()
        return [{"ref": f"{doc}#{anchor}", "heading": heading, "text": text, "score": round(float(score), 4)}
                for doc, anchor, heading, text, score in rows]
