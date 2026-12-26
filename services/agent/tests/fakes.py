"""Shim: the fakes moved to `agent.devtools.fakes` (shared with evals and demo mode)."""

from agent.devtools.fakes import *  # noqa: F403
from agent.devtools.fakes import (  # noqa: F401
    Call,
    FakeBusinessApi,
    FakeRetriever,
    api_error,
    cite,
    demo_api,
    kb_passages,
    unavailable,
)
