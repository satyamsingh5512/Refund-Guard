"""Payments service client with the worker's token (the only token allowed to call POST /refunds)."""
from __future__ import annotations

from typing import Any

import httpx


class PaymentsError(RuntimeError):
    pass


class PaymentsClient:
    def __init__(self, base_url: str, token: str, timeout: float = 10):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout,
                                       headers={"Authorization": f"Bearer {token}"})

    async def _get(self, path: str, **params: Any) -> dict[str, Any] | None:
        r = await self._http.get(path, params=params or None)
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise PaymentsError(f"GET {path}: {r.status_code} {r.text[:200]}")
        return r.json()

    async def _post(self, path: str, body: dict[str, Any] | None = None,
                    headers: dict[str, str] | None = None) -> httpx.Response:
        return await self._http.post(path, json=body or {}, headers=headers)

    async def get_ticket(self, ticket_id: str) -> dict[str, Any] | None:
        return await self._get(f"/tickets/{ticket_id}")

    async def get_proposal(self, ticket_id: str) -> dict[str, Any] | None:
        return await self._get(f"/tickets/{ticket_id}/proposal")

    async def get_payment(self, payment_id: str) -> dict[str, Any] | None:
        return await self._get(f"/payments/{payment_id}")

    async def get_customer(self, customer_id: str) -> dict[str, Any] | None:
        return await self._get(f"/customers/{customer_id}")

    async def customer_payments(self, customer_id: str, days: int) -> list[dict[str, Any]]:
        data = await self._get(f"/customers/{customer_id}/payments", days=days)
        return (data or {}).get("payments", [])

    async def customer_refunds(self, customer_id: str) -> list[dict[str, Any]]:
        data = await self._get(f"/customers/{customer_id}/refunds")
        return (data or {}).get("refunds", [])

    async def record_decision(self, proposal_id: int, result: str, hits: list[dict[str, Any]]) -> dict[str, Any]:
        r = await self._post("/decisions", {"proposal_id": proposal_id, "policy_result": result, "rule_hits": hits})
        if r.status_code >= 400:
            raise PaymentsError(f"POST /decisions: {r.status_code} {r.text[:200]}")
        return r.json()

    async def expire_decision(self, decision_id: int) -> None:
        r = await self._post(f"/decisions/{decision_id}/expire")
        if r.status_code >= 400:
            raise PaymentsError(f"expire decision: {r.status_code} {r.text[:200]}")

    async def set_ticket_status(self, ticket_id: str, status: str, details: dict[str, Any]) -> None:
        r = await self._post(f"/tickets/{ticket_id}/status", {"status": status, "details": details})
        if r.status_code >= 400:
            raise PaymentsError(f"set status: {r.status_code} {r.text[:200]}")

    async def create_refund(self, key: str, body: dict[str, Any]) -> httpx.Response:
        return await self._post("/refunds", body, headers={"Idempotency-Key": key})

    async def aclose(self) -> None:
        await self._http.aclose()
