"""`AdkLLM`: the real `StructuredLLM` (Google ADK `LlmAgent` + Gemini) for stages A, C and F.

One `LlmAgent` per (stage, output schema), built lazily and cached:

    understand → settings.gemini_lite_model, temperature 0
    plan       → settings.gemini_model,      temperature 0
    reply      → settings.gemini_model,      temperature 0.4

Each agent has `output_schema` (Gemini JSON mode), no tools, no agent transfer, and its prompt
from `llm/prompts/<stage>.md` as the instruction. The instruction is passed as a callable
(ADK `InstructionProvider`) so ADK does NOT run `{state}` template injection over the prompt text,
which contains literal JSON braces.

`generate()` sends the payload as one JSON user message in a fresh in-memory session and parses the
final response text into the requested schema. Retries:
- rate limit (429 / RESOURCE_EXHAUSTED), 5xx, timeouts → up to 3 attempts, exponential backoff;
- invalid JSON / schema mismatch / empty or blocked response → retried once;
- anything else (bad key, 4xx, network/proxy) → `LLMError` immediately.

The API key is passed explicitly to `google.genai.Client(api_key=..., vertexai=False)` (no
env-var mutation, Vertex off regardless of GOOGLE_GENAI_USE_VERTEXAI). It is never logged.
No key → `LLMError` before any network call. ADK / genai imports are lazy so importing this module
is cheap and unit tests never build a real client; tests override `_run_once`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from ..config import Settings, get_settings
from .base import LLMError, Stage

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

PROMPTS_DIR = Path(__file__).parent / "prompts"
APP_NAME = "shipright"
USER_ID = "shipright-pipeline"
STAGES: tuple[str, ...] = ("understand", "plan", "reply")
TEMPERATURE: dict[str, float] = {"understand": 0.0, "plan": 0.0, "reply": 0.4}
RETRYABLE_CODES = {429, 500, 502, 503, 504}
_HTTPX_TIMEOUTS = {"ReadTimeout", "WriteTimeout", "PoolTimeout", "ConnectTimeout", "TimeoutException"}
_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)

Sleep = Callable[[float], Awaitable[None]]


class InvalidOutput(Exception):
    """The model answered, but not with a usable structured response (retried once)."""


def load_prompt(stage: str) -> str:
    return (PROMPTS_DIR / f"{stage}.md").read_text()


def parse_output[M: BaseModel](text: str, schema: type[M]) -> M:
    """Final response text → `schema`. Tolerates a ```json fence; raises InvalidOutput."""
    if not text or not text.strip():
        raise InvalidOutput("empty response")
    m = _FENCE.match(text)
    raw = m.group(1) if m else text
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise InvalidOutput(f"response is not JSON ({e.msg} at {e.pos})") from e
    try:
        return schema.model_validate(data)
    except ValidationError as e:
        raise InvalidOutput(f"response does not match {schema.__name__}: {e.error_count()} error(s)") from e


def classify(exc: BaseException) -> str:
    """'retry' for rate limits / 5xx / timeouts, 'invalid' for bad model output, else 'fatal'."""
    if isinstance(exc, InvalidOutput):
        return "invalid"
    if isinstance(exc, TimeoutError):  # asyncio.wait_for → TimeoutError (3.11+)
        return "retry"
    code = getattr(exc, "code", None)
    status = str(getattr(exc, "status", "") or "")
    if _is_genai_api_error(exc):
        retry = code in RETRYABLE_CODES or (isinstance(code, int) and code >= 500)
        return "retry" if retry or status == "RESOURCE_EXHAUSTED" else "fatal"
    if type(exc).__name__ in _HTTPX_TIMEOUTS:
        return "retry"  # httpx timeouts, without importing httpx here
    return "fatal"


def _is_genai_api_error(exc: BaseException) -> bool:
    try:
        from google.genai import errors
    except ImportError:  # pragma: no cover - google-genai is a hard dependency
        return False
    return isinstance(exc, errors.APIError)


def _describe(exc: BaseException) -> str:
    """Short, secret-free description (never str() of arbitrary exceptions: may echo request data)."""
    if _is_genai_api_error(exc):
        return f"{type(exc).__name__} {getattr(exc, 'code', '')} {getattr(exc, 'status', '') or ''}".strip()
    if isinstance(exc, InvalidOutput):
        return f"invalid output: {exc}"
    return type(exc).__name__


class AdkLLM:
    """StructuredLLM backed by Google ADK + Gemini. See module docstring."""

    def __init__(self, settings: Settings | None = None, *, max_attempts: int = 3,
                 invalid_retries: int = 1, base_delay_s: float = 1.0, max_delay_s: float = 8.0,
                 timeout_s: float = 60.0, sleep: Sleep = asyncio.sleep):
        self._settings = settings or get_settings()
        self.max_attempts = max_attempts
        self.invalid_retries = invalid_retries
        self.base_delay_s = base_delay_s
        self.max_delay_s = max_delay_s
        self.timeout_s = timeout_s
        self._sleep = sleep
        self._runners: dict[tuple[str, type[BaseModel]], Any] = {}

    # ---------- public ----------

    def model_for(self, stage: str) -> str:
        s = self._settings
        return s.gemini_lite_model if stage == "understand" else s.gemini_model

    async def generate(self, stage: Stage, payload: dict[str, Any], schema: type[T]) -> T:
        if stage not in STAGES:
            raise LLMError(f"unknown LLM stage '{stage}'")
        if not self._settings.google_api_key:
            raise LLMError("GOOGLE_API_KEY is not set (.env); Gemini stages are unavailable")
        try:
            message = json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError) as e:
            raise LLMError(f"{stage}: payload is not JSON-serialisable ({type(e).__name__})") from e

        retries = invalid = 0
        while True:
            try:
                text = await asyncio.wait_for(self._run_once(stage, message, schema), self.timeout_s)
                return parse_output(text, schema)
            except Exception as e:
                kind = classify(e)
                what = _describe(e)
                if kind == "invalid" and invalid < self.invalid_retries:
                    invalid += 1
                    log.warning("%s: %s; retrying once", stage, what)
                    continue
                if kind == "retry" and retries + 1 < self.max_attempts:
                    delay = min(self.base_delay_s * 2 ** retries, self.max_delay_s)
                    retries += 1
                    log.warning("%s: %s; retry %d/%d in %.1fs", stage, what, retries,
                                self.max_attempts - 1, delay)
                    await self._sleep(delay)
                    continue
                raise LLMError(f"{stage} ({self.model_for(stage)}) failed: {what}") from e

    # ---------- the single ADK call (tests override this) ----------

    async def _run_once(self, stage: str, message: str, schema: type[BaseModel]) -> str:
        """One ADK invocation in a fresh in-memory session → final response text.
        Model errors (finish_reason SAFETY/MAX_TOKENS…) raise InvalidOutput; API errors propagate."""
        from google.genai import types

        runner = self._runner(stage, schema)
        session = await runner.session_service.create_session(app_name=APP_NAME, user_id=USER_ID,
                                                              session_id=f"{stage}-{uuid.uuid4().hex}")
        content = types.Content(role="user", parts=[types.Part(text=message)])
        text: str | None = None
        try:
            async for event in runner.run_async(user_id=USER_ID, session_id=session.id, new_message=content):
                if event.error_code:
                    raise InvalidOutput(f"model returned {event.error_code}")
                if event.author != runner.agent.name or not event.is_final_response():
                    continue
                parts = event.content.parts if event.content and event.content.parts else []
                chunk = "".join(p.text for p in parts if p.text and not p.thought)
                if chunk.strip():
                    text = chunk
        finally:
            await runner.session_service.delete_session(app_name=APP_NAME, user_id=USER_ID,
                                                        session_id=session.id)
        if text is None:
            raise InvalidOutput("no final response")
        return text

    def _runner(self, stage: str, schema: type[BaseModel]) -> Any:
        key = (stage, schema)
        if key not in self._runners:
            self._runners[key] = self._build_runner(stage, schema)
        return self._runners[key]

    def _build_runner(self, stage: str, schema: type[BaseModel]) -> Any:
        from google.adk.agents import LlmAgent
        from google.adk.runners import Runner
        from google.adk.sessions import InMemorySessionService
        from google.genai import types

        prompt = load_prompt(stage)
        agent = LlmAgent(
            name=f"shipright_{stage}",
            model=_gemini(self.model_for(stage), self._settings.google_api_key, self.timeout_s),
            instruction=lambda _ctx: prompt,  # provider → bypasses ADK {state} injection
            output_schema=schema,
            include_contents="none",
            disallow_transfer_to_parent=True,
            disallow_transfer_to_peers=True,
            generate_content_config=types.GenerateContentConfig(temperature=TEMPERATURE[stage]),
        )
        return Runner(app_name=APP_NAME, agent=agent, session_service=InMemorySessionService())


def _gemini(model: str, api_key: str, timeout_s: float) -> Any:
    """ADK `Gemini` model whose genai client gets the key explicitly and never uses Vertex."""
    return _gemini_class()(model=model, api_key=api_key, timeout_s=timeout_s)


@lru_cache
def _gemini_class() -> type:
    from functools import cached_property

    from google.adk.models import Gemini
    from google.genai import Client, types
    from pydantic import PrivateAttr

    class KeyedGemini(Gemini):
        _api_key: str = PrivateAttr(default="")
        _timeout_ms: int = PrivateAttr(default=60_000)

        def __init__(self, *, api_key: str, timeout_s: float, **kwargs: Any):
            super().__init__(**kwargs)
            self._api_key = api_key
            self._timeout_ms = int(timeout_s * 1000)

        @cached_property
        def api_client(self) -> Client:  # documented ADK customisation point
            http = types.HttpOptions(headers=self._tracking_headers(), timeout=self._timeout_ms)
            return Client(api_key=self._api_key, vertexai=False, http_options=http)

    return KeyedGemini


@lru_cache
def get_llm() -> AdkLLM:
    return AdkLLM()
