"""Agent settings and file locations, read from the environment."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

_REPO = Path(__file__).resolve().parents[2]


def _path(env: str, default: Path) -> Path:
    return Path(os.environ[env]) if os.environ.get(env) else default


PROMPTS_DIR = _path("PROMPTS_DIR", _REPO / "agent" / "prompts")
PRICING_FILE = _path("PRICING_FILE", _REPO / "config" / "pricing.yml")


@dataclass(frozen=True)
class Caps:
    """Hard caps per ticket. Hitting any of them turns the proposal into `escalate`."""

    max_tool_calls: int = 6
    max_llm_calls: int = 3
    max_total_tokens: int = 16_000

    @classmethod
    def from_env(cls) -> Caps:
        return cls(
            max_tool_calls=int(os.environ.get("AGENT_MAX_TOOL_CALLS", 6)),
            max_llm_calls=int(os.environ.get("AGENT_MAX_LLM_CALLS", 3)),
            max_total_tokens=int(os.environ.get("AGENT_MAX_TOTAL_TOKENS", 16_000)),
        )


@lru_cache(maxsize=1)
def _pricing() -> dict[str, dict[str, float]]:
    if not PRICING_FILE.exists():
        return {}
    return (yaml.safe_load(PRICING_FILE.read_text()) or {}).get("models", {}) or {}


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float | None:
    """Cost of a call, or None when the model has no price in config/pricing.yml."""
    price = _pricing().get(model)
    if price is None:
        return None
    return round(tokens_in * price["input_per_mtok"] / 1e6 + tokens_out * price["output_per_mtok"] / 1e6, 6)
