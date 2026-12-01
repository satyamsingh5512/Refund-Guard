"""The proposal schema (structured output). Anything that does not validate becomes `escalate`."""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

Action = Literal["full_refund", "partial_refund", "no_refund", "escalate"]
Category = Literal["duplicate_charge", "not_received", "quality", "fraud_claim", "other"]
REFUND_ACTIONS = ("full_refund", "partial_refund")
CATEGORIES: tuple[str, ...] = ("duplicate_charge", "not_received", "quality", "fraud_claim", "other")

ESCALATION_REPLY = (
    "Thanks for reaching out. I've passed your request to a specialist, who will get back to you shortly."
)


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Action
    payment_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]{1,64}$")
    amount_paise: int = Field(default=0, ge=0, le=100_000_000)
    category: Category
    evidence: list[str] = Field(default_factory=list, max_length=20)
    policy_refs: list[str] = Field(default_factory=list, max_length=10)
    confidence: float = Field(ge=0.0, le=1.0)
    customer_reply: str = Field(min_length=1, max_length=2000)

    @field_validator("evidence", "policy_refs", mode="before")
    @classmethod
    def _trim_items(cls, v: Any) -> Any:
        if isinstance(v, list):
            return [str(x)[:500] for x in v]
        return v

    @model_validator(mode="after")
    def _consistent(self) -> Proposal:
        if self.action in REFUND_ACTIONS:
            if not self.payment_id:
                raise ValueError("refund actions need a payment_id")
            if self.amount_paise <= 0:
                raise ValueError("refund actions need a positive amount_paise")
        else:
            # No money moves for these actions; a stray amount is meaningless, so normalise it to 0.
            self.amount_paise = 0
        return self

    @property
    def is_refund(self) -> bool:
        return self.action in REFUND_ACTIONS


def escalate(category: str = "other", reason: str = "", evidence: list[str] | None = None) -> Proposal:
    cat = category if category in CATEGORIES else "other"
    ev = list(evidence or [])
    if reason:
        ev.append(f"escalated: {reason}")
    return Proposal(action="escalate", payment_id=None, amount_paise=0, category=cat,  # type: ignore[arg-type]
                    evidence=ev[-20:], policy_refs=[], confidence=0.0, customer_reply=ESCALATION_REPLY)


_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


def extract_json(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a model response (models often wrap it in ``` fences)."""
    text = text.strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        match = _JSON_BLOCK.search(text)
        if not match:
            raise ValueError("no JSON object in model output") from None
        value = json.loads(match.group(0))
    if not isinstance(value, dict):
        raise ValueError("model output is not a JSON object")
    return value


def parse_proposal(text: str) -> tuple[Proposal | None, str | None]:
    """Returns (proposal, None) or (None, error)."""
    try:
        return Proposal.model_validate(extract_json(text)), None
    except (ValueError, ValidationError) as e:
        return None, str(e)[:500]


def proposal_json_schema() -> str:
    return json.dumps(Proposal.model_json_schema(), indent=2)
