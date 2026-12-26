"""LLM contract used by stages A (understand), C (plan), F (reply).

Stages never import ADK directly; they call `StructuredLLM.generate`. The real implementation is
`llm.agents.AdkLLM` (Google ADK + Gemini). Tests and evals use `ScriptedLLM`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
Stage = Literal["understand", "plan", "reply"]


class LLMError(RuntimeError):
    """A stage could not get a valid structured answer (after retries). Callers fail safe."""


class StructuredLLM(Protocol):
    async def generate(self, stage: Stage, payload: dict[str, Any], schema: type[T]) -> T:
        """Send `payload` (JSON-serialisable) to the stage's agent; return a validated `schema`
        instance. Raise LLMError on transport failure, rate limit after retries, or invalid output."""


Script = BaseModel | Exception | Callable[[dict[str, Any]], BaseModel]


class ScriptedLLM:
    """Deterministic fake. Per stage, a queue of responses (model instance, exception to raise, or
    callable(payload) -> model). A single non-list value is reused for every call.
    Every call is recorded in `.calls` as (stage, payload)."""

    def __init__(self, **scripts: Script | list[Script]):
        self._scripts = scripts
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def generate(self, stage: Stage, payload: dict[str, Any], schema: type[T]) -> T:
        self.calls.append((stage, payload))
        script = self._scripts.get(stage)
        if script is None:
            raise LLMError(f"ScriptedLLM: no script for stage '{stage}'")
        if isinstance(script, list):
            if not script:
                raise LLMError(f"ScriptedLLM: script for '{stage}' exhausted")
            item = script.pop(0)
        else:
            item = script
        if isinstance(item, Exception):
            raise item
        out = item(payload) if callable(item) and not isinstance(item, BaseModel) else item
        return schema.model_validate(out.model_dump() if isinstance(out, BaseModel) else out)

    def stage_calls(self, stage: str) -> list[dict[str, Any]]:
        return [p for s, p in self.calls if s == stage]
