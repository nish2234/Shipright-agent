"""AdkLLM without network: key check, retry/backoff classification, JSON parsing.

The single ADK call (`AdkLLM._run_once`) is replaced by a scripted fake. One test runs the REAL
ADK runner/session/event plumbing with a fake in-process `BaseLlm`, so no request leaves the process.
"""

from __future__ import annotations

from typing import Any

import pytest
from agent.config import Settings
from agent.llm import agents
from agent.llm.agents import AdkLLM, InvalidOutput, classify, parse_output
from agent.llm.base import LLMError
from agent.llm.schemas import PlanOut, ReplyOut, UnderstandOut
from google.genai import errors as genai_errors

GOOD = '{"subject": "Hi", "body": "Hello {there}"}'


def settings(key: str = "test-key") -> Settings:
    return Settings(database_url="postgresql+psycopg://x:y@localhost:1/z", google_api_key=key,
                    gemini_lite_model="lite-model", gemini_model="flash-model")


class Scripted(AdkLLM):
    """AdkLLM whose single ADK call returns/raises scripted items."""

    def __init__(self, items: list[Any], **kw: Any):
        self.delays: list[float] = []

        async def sleep(d: float) -> None:
            self.delays.append(d)

        super().__init__(settings(), sleep=sleep, **kw)
        self.items = list(items)
        self.calls: list[tuple[str, str]] = []

    async def _run_once(self, stage: str, message: str, schema: type) -> str:
        self.calls.append((stage, message))
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def api_error(code: int, status: str = "") -> genai_errors.APIError:
    cls = genai_errors.ClientError if code < 500 else genai_errors.ServerError
    return cls(code, {"error": {"code": code, "status": status, "message": "m"}})


# ---------- no key ----------

async def test_no_key_raises_without_any_call(monkeypatch):
    def boom(*_a: Any, **_k: Any):
        raise AssertionError("must not build a runner without a key")

    llm = AdkLLM(settings(key=""))
    monkeypatch.setattr(llm, "_run_once", boom)
    monkeypatch.setattr(llm, "_build_runner", boom)
    with pytest.raises(LLMError, match="GOOGLE_API_KEY"):
        await llm.generate("reply", {"x": 1}, ReplyOut)


def test_get_llm_is_cached_and_import_is_cheap():
    assert agents.get_llm() is agents.get_llm()
    assert agents.get_llm()._runners == {}  # nothing built until first generate


def test_models_per_stage():
    llm = AdkLLM(settings())
    assert llm.model_for("understand") == "lite-model"
    assert llm.model_for("plan") == llm.model_for("reply") == "flash-model"


async def test_unknown_stage_is_llm_error():
    with pytest.raises(LLMError):
        await Scripted([GOOD]).generate("summarise", {}, ReplyOut)  # type: ignore[arg-type]


# ---------- parsing ----------

def test_parse_output_plain_and_fenced():
    assert parse_output(GOOD, ReplyOut).body == "Hello {there}"
    assert parse_output(f"```json\n{GOOD}\n```", ReplyOut).subject == "Hi"


@pytest.mark.parametrize("text", ["", "   ", "not json", "[1]", '{"subject": "only"}'])
def test_parse_output_invalid(text):
    with pytest.raises(InvalidOutput):
        parse_output(text, ReplyOut)


async def test_generate_sends_payload_as_json_and_returns_schema():
    llm = Scripted(['{"actions": [], "needs_more_info": ["photo"]}'])
    out = await llm.generate("plan", {"message": "café", "n": 1}, PlanOut)
    assert isinstance(out, PlanOut) and out.needs_more_info == ["photo"]
    assert llm.calls == [("plan", '{"message": "café", "n": 1}')]


# ---------- retry classification ----------

@pytest.mark.parametrize("exc,kind", [
    (api_error(429, "RESOURCE_EXHAUSTED"), "retry"),
    (api_error(503, "UNAVAILABLE"), "retry"),
    (api_error(500), "retry"),
    (TimeoutError(), "retry"),
    (InvalidOutput("x"), "invalid"),
    (api_error(400, "INVALID_ARGUMENT"), "fatal"),
    (api_error(403, "PERMISSION_DENIED"), "fatal"),
    (ConnectionError("proxy"), "fatal"),
    (ValueError("x"), "fatal"),
])
def test_classify(exc, kind):
    assert classify(exc) == kind


async def test_rate_limit_retried_with_exponential_backoff_then_succeeds():
    llm = Scripted([api_error(429, "RESOURCE_EXHAUSTED"), api_error(503), GOOD])
    out = await llm.generate("reply", {}, ReplyOut)
    assert out.subject == "Hi"
    assert llm.delays == [1.0, 2.0]
    assert len(llm.calls) == 3


async def test_transient_errors_give_up_after_3_attempts():
    llm = Scripted([api_error(429), TimeoutError(), api_error(500), GOOD])
    with pytest.raises(LLMError, match="500"):
        await llm.generate("plan", {}, PlanOut)
    assert len(llm.calls) == 3
    assert llm.delays == [1.0, 2.0]


async def test_invalid_output_retried_once_then_llm_error():
    llm = Scripted(["nope", '{"wrong": true}', GOOD])
    with pytest.raises(LLMError, match="invalid output"):
        await llm.generate("understand", {}, UnderstandOut)
    assert len(llm.calls) == 2
    assert llm.delays == []


async def test_invalid_output_once_then_valid():
    llm = Scripted(["nope", GOOD])
    assert (await llm.generate("reply", {}, ReplyOut)).body == "Hello {there}"


async def test_fatal_error_not_retried_and_key_not_leaked():
    llm = Scripted([api_error(400, "INVALID_ARGUMENT"), GOOD])
    with pytest.raises(LLMError) as ei:
        await llm.generate("reply", {}, ReplyOut)
    assert len(llm.calls) == 1
    assert "test-key" not in str(ei.value)


async def test_timeout_is_enforced_and_retried():
    import asyncio

    class Slow(Scripted):
        async def _run_once(self, stage: str, message: str, schema: type) -> str:
            self.calls.append((stage, message))
            if len(self.calls) == 1:
                await asyncio.sleep(1)
            return GOOD

    llm = Slow([], timeout_s=0.01)
    assert (await llm.generate("reply", {}, ReplyOut)).subject == "Hi"
    assert len(llm.calls) == 2


# ---------- real ADK plumbing with an in-process fake model ----------

async def test_run_once_through_real_adk_runner(monkeypatch):
    from google.adk.models import BaseLlm, LlmResponse
    from google.genai import types

    seen: list[Any] = []

    class FakeModel(BaseLlm):
        model: str = "fake"

        async def generate_content_async(self, llm_request, stream=False):
            seen.append(llm_request)
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=GOOD)]))

    monkeypatch.setattr(agents, "_gemini", lambda *_a, **_k: FakeModel())
    llm = AdkLLM(settings())
    out = await llm.generate("reply", {"note": "{not_a_state_var}"}, ReplyOut)
    out2 = await llm.generate("reply", {"note": "second"}, ReplyOut)
    assert out.body == "Hello {there}" and out2.subject == "Hi"

    req = seen[0]
    assert req.config.system_instruction.startswith(agents.load_prompt("reply"))  # braces untouched
    assert req.config.response_schema is ReplyOut
    assert req.config.response_mime_type == "application/json"
    assert req.config.temperature == 0.4
    assert not req.config.tools
    assert [c.parts[0].text for c in seen[1].contents] == ['{"note": "second"}']  # fresh session
    assert len(llm._runners) == 1  # agent/runner cached per stage


async def test_run_once_model_error_event_is_invalid_output(monkeypatch):
    from google.adk.models import BaseLlm, LlmResponse

    class Blocked(BaseLlm):
        model: str = "fake"

        async def generate_content_async(self, llm_request, stream=False):
            yield LlmResponse(error_code="SAFETY", error_message="blocked")

    monkeypatch.setattr(agents, "_gemini", lambda *_a, **_k: Blocked())
    llm = AdkLLM(settings(), sleep=lambda _d: None)  # type: ignore[arg-type]
    with pytest.raises(LLMError, match="SAFETY"):
        await llm.generate("understand", {}, UnderstandOut)


def test_keyed_gemini_client_uses_explicit_key_and_no_vertex(monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    m = agents._gemini("gemini-flash-latest", "k-123", 5)
    client = m.api_client  # constructing the client makes no network call
    assert client.vertexai is False
    assert client._api_client.api_key == "k-123"
    assert "k-123" not in repr(m)
