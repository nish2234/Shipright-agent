"""Fault injection applied to non-admin routes (docs/API.md §3)."""

import asyncio
import random

from fastapi import Request
from fastapi.responses import JSONResponse

from .schemas import FaultConfig

_config = FaultConfig()


def get_config() -> FaultConfig:
    return _config


def set_config(cfg: FaultConfig) -> FaultConfig:
    global _config
    _config = cfg
    return _config


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status,
                        content={"error": {"code": code, "message": message, "details": {}}})


async def fault_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/v1/admin") or not path.startswith("/v1/"):
        return await call_next(request)

    cfg = _config
    if cfg.mode == "latency":
        await asyncio.sleep(cfg.latency_ms / 1000)
    elif cfg.mode == "timeout":
        await asyncio.sleep(max(cfg.latency_ms, 30_000) / 1000)
        return _error(504, "upstream_unavailable", "Injected timeout")
    elif cfg.mode == "error_5xx" and random.random() < (cfg.rate or 1.0):
        return _error(503, "upstream_unavailable", "Injected 5xx")
    elif cfg.mode == "flaky" and random.random() < cfg.rate:
        return _error(502, "upstream_error", "Injected flaky failure")
    return await call_next(request)
