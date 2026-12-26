import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import admin, cases, chat, evals, tenants
from .config import Settings, get_settings
from .errors import install_error_handlers
from .llm.agents import STAGES, AdkLLM
from .policy.loader import PolicyError, validate_all

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Bad tenant policy must stop the service, never be silently ignored (RULES.md §7).
    errors = validate_all()
    if errors:
        raise PolicyError(errors)
    settings = get_settings()
    if settings.demo_mode:
        from .devtools.demo import get_world

        world = get_world()  # build now: fail fast if the demo fakes can't load
        log.warning("DEMO MODE: in-memory business data + cases for %s (demo personas; no database, "
                    "no business-api). All data resets on restart or POST /v1/admin/reset.",
                    ", ".join(world.tenants))
        if not settings.google_api_key:
            log.warning("DEMO MODE: GOOGLE_API_KEY is not set; chats will fall back to human review.")
    yield


app = FastAPI(title="ShipRight agent-service", version="0.1.0", lifespan=lifespan)
install_error_handlers(app)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list,
    # Local dev: Vite moves to :5174, :5175… when :5173 is busy, and some browsers use 127.0.0.1.
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1):\d+",
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Admin-Key"],
)


@app.get("/healthz", tags=["health"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/meta", tags=["health"])
def meta(settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """Runtime info for the UI (demo-mode banner, model ids per LLM stage)."""
    llm = AdkLLM(settings)  # no client is built; only reads the model ids from settings
    return {"demo_mode": settings.demo_mode, "models": {stage: llm.model_for(stage) for stage in STAGES}}


for r in (tenants, chat, cases, evals, admin):
    app.include_router(r.router)
