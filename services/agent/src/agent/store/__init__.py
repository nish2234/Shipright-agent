"""Case persistence (agent.cases / agent.case_actions / agent.case_messages). Contract: store.base."""

from __future__ import annotations

from functools import lru_cache

from .base import OPEN_STATUSES, CaseNotFound, CaseStore
from .cases import SqlCaseStore
from .ids import new_case_id
from .memory import MemoryCaseStore

__all__ = [
    "OPEN_STATUSES", "CaseNotFound", "CaseStore", "MemoryCaseStore", "SqlCaseStore",
    "get_store", "new_case_id",
]


@lru_cache
def get_store() -> CaseStore:
    """The service's store (FastAPI dependency; tests override it with a MemoryCaseStore).
    Demo mode: the in-memory store of the demo world (agent.devtools.demo)."""
    from ..config import get_settings

    if get_settings().demo_mode:
        from ..devtools.demo import get_world

        return get_world().store
    return SqlCaseStore()
