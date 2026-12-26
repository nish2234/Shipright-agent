"""Gemini quota helpers: a global request throttle and a per-scenario call counter.

`CountingLLM` wraps any `StructuredLLM` (structural typing; no agent import needed here). Every
`generate()` is one counted LLM call (AdkLLM's internal retries are not counted separately). Errors
that look like a rate limit / quota exhaustion set `rate_limited`, so the runner can sleep and retry
the scenario once — the pipeline itself swallows them (understand → `other`, reply → template).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

RATE_LIMIT_MARKERS = ("429", "RESOURCE_EXHAUSTED", "rate limit", "quota")


def is_rate_limit(exc: BaseException) -> bool:
    text = f"{type(exc).__name__} {exc}"
    cause = exc.__cause__
    if cause is not None:
        text += f" {type(cause).__name__} {getattr(cause, 'code', '')} {getattr(cause, 'status', '')}"
    return any(m.lower() in text.lower() for m in RATE_LIMIT_MARKERS)


class Throttle:
    """At most `rpm` LLM calls per minute, spaced evenly (free-tier friendly). rpm <= 0: off."""

    def __init__(self, rpm: float | None, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep):
        self.interval = 60.0 / rpm if rpm and rpm > 0 else 0.0
        self._clock, self._sleep = clock, sleep
        self._next = 0.0
        self.waited_s = 0.0

    async def wait(self, slots: int = 1) -> None:
        """Wait for the next free slot, then reserve `slots` calls' worth of spacing."""
        if not self.interval:
            return
        now = self._clock()
        delay = self._next - now
        if delay > 0:
            await self._sleep(delay)
            self.waited_s += delay
            now += delay
        self._next = now + self.interval * max(1, slots)


class CountingLLM:
    def __init__(self, inner: Any, throttle: Throttle | None = None):
        self.inner = inner
        self.throttle = throttle
        self.calls = 0
        self.rate_limited = False
        self.errors: list[str] = []

    async def generate(self, stage: str, payload: dict[str, Any], schema: type) -> Any:
        if self.throttle is not None:
            await self.throttle.wait()
        self.calls += 1
        try:
            return await self.inner.generate(stage, payload, schema)
        except Exception as e:
            if is_rate_limit(e):
                self.rate_limited = True
            self.errors.append(f"{stage}: {type(e).__name__}")
            raise
