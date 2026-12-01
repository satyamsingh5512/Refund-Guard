"""Langfuse tracing: one trace per ticket, with a span per graph node and a generation per LLM call.

Tracing is optional (enabled when LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set) and never allowed
to break an agent run. PII (emails, phone numbers, card-like numbers) is masked before anything leaves
the process.
"""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

log = logging.getLogger(__name__)

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\w)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\w)|(?<!\w)\+\d{1,3}[\s-]?\d{6,12}(?!\w)")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def mask_pii(data: Any) -> Any:
    if isinstance(data, str):
        out = _EMAIL.sub("[email]", data)
        out = _CARD.sub("[number]", out)
        return _PHONE.sub("[phone]", out)
    if isinstance(data, dict):
        return {k: mask_pii(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [mask_pii(v) for v in data]
    return data


class _NoopObs:
    trace_id: str | None = None

    def update(self, **_: Any) -> None:
        pass

    def end(self) -> None:
        pass

    @contextmanager
    def child(self, name: str, **_: Any) -> Iterator[_NoopObs]:
        yield self


class _Obs:
    def __init__(self, inner: Any):
        self._inner = inner
        self.trace_id = getattr(inner, "trace_id", None)

    def update(self, **kw: Any) -> None:
        try:
            self._inner.update(**kw)
        except Exception:  # tracing must never fail the run
            log.debug("langfuse update failed", exc_info=True)

    def end(self) -> None:
        try:
            self._inner.end()
        except Exception:
            log.debug("langfuse end failed", exc_info=True)

    @contextmanager
    def child(self, name: str, as_type: str = "span", **kw: Any) -> Iterator[_Obs | _NoopObs]:
        try:
            obs: _Obs | _NoopObs = _Obs(self._inner.start_observation(name=name, as_type=as_type, **kw))
        except Exception:
            log.debug("langfuse child failed", exc_info=True)
            obs = _NoopObs()
        try:
            yield obs
        finally:
            obs.end()


class Tracer:
    def __init__(self) -> None:
        self._client: Any = None
        if os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"):
            try:
                from langfuse import Langfuse

                self._client = Langfuse(mask=lambda *, data, **_: mask_pii(data))
            except Exception:
                log.warning("langfuse init failed; tracing disabled", exc_info=True)

    @property
    def enabled(self) -> bool:
        return self._client is not None

    @contextmanager
    def trace(self, ticket_id: str, **kw: Any) -> Iterator[_Obs | _NoopObs]:
        if not self._client:
            yield _NoopObs()
            return
        try:
            # Deterministic trace id per ticket, so an activity retry lands in the same trace.
            trace_id = self._client.create_trace_id(seed=ticket_id)
            root = _Obs(self._client.start_observation(
                trace_context={"trace_id": trace_id}, name="refund-agent", as_type="agent", **kw))
            root.trace_id = trace_id
        except Exception:
            log.warning("langfuse trace start failed", exc_info=True)
            yield _NoopObs()
            return
        try:
            yield root
        finally:
            root.end()

    def trace_url(self, trace_id: str | None) -> str | None:
        if not self._client or not trace_id:
            return None
        try:
            return self._client.get_trace_url(trace_id=trace_id)
        except Exception:
            return None

    def flush(self) -> None:
        if self._client:
            try:
                self._client.flush()
            except Exception:
                log.debug("langfuse flush failed", exc_info=True)
