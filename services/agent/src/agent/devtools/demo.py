"""Demo mode (DEMO_MODE=1): the whole product without a database or a business-api process.

`DemoWorld` holds, per process:
- one `FakeBusinessApi.demo(tenant)` per tenant in tenants/ (catalog + demo personas, README table),
- a `MemoryCaseStore` (what GET /v1/cases shows),
- a `FakeRetriever` (each tenant's real KB sections as passages; no embeddings, no reranker).

The LLM is the real one (`agent.llm.agents.get_llm()`, Gemini via GOOGLE_API_KEY).
Everything is in memory: a restart or POST /v1/admin/reset gives fresh demo data.

Wiring (all lazy, so the production path never imports this module or `business_api`):
`pipeline.get_deps()` → `demo_deps()`, `pipeline.get_api_factory()` → `demo_api_factory`,
`store.get_store()` → `get_world().store`, admin reset → `get_world().reset()`.
"""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache

from ..errors import ApiError
from ..llm.base import StructuredLLM
from ..pipeline import PipelineDeps
from ..policy.loader import tenant_ids
from ..store.memory import MemoryCaseStore
from .fakes import FakeBusinessApi, FakeRetriever


class DemoWorld:
    def __init__(self, tenants: list[str] | None = None):
        self.tenants = list(tenants) if tenants is not None else tenant_ids()
        self._lock = threading.Lock()
        # Stable instances: the cached PipelineDeps / get_store() keep references to these.
        self.store = MemoryCaseStore()
        self.retriever = FakeRetriever()
        self.apis: dict[str, FakeBusinessApi] = {}
        self.reset()

    def reset(self) -> None:
        """Fresh demo data for every tenant (timelines relative to now) and no cases."""
        apis = {t: FakeBusinessApi.demo(t) for t in self.tenants}
        with self._lock:
            self.apis = apis
            self.store.reset()
            self.retriever.queries.clear()

    def api(self, tenant_id: str) -> FakeBusinessApi:
        try:
            return self.apis[tenant_id]
        except KeyError:
            raise ApiError(404, "not_found", f"Unknown tenant '{tenant_id}'") from None


@lru_cache
def get_world() -> DemoWorld:
    return DemoWorld()


@asynccontextmanager
async def demo_api_factory(tenant_id: str) -> AsyncIterator[FakeBusinessApi]:
    """Same shape as `BusinessApiClient(tenant_id)`: an async context manager yielding the client."""
    yield get_world().api(tenant_id)


def demo_deps(llm: StructuredLLM | None = None) -> PipelineDeps:
    """Pipeline wiring for demo mode: in-memory world + the real LLM (unless one is passed)."""
    if llm is None:
        from ..llm.agents import get_llm

        llm = get_llm()
    world = get_world()
    return PipelineDeps(store=world.store, llm=llm, retriever=world.retriever,
                        api_factory=demo_api_factory)
