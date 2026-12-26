"""Idempotent writes (docs/API.md §1.2).

The key row is inserted first, inside the same transaction as the write:
- a concurrent request with the same key blocks on the unique index until we commit, then replays;
- if the write fails (409 invalid_state, carrier down, ...) the whole transaction, key included, is
  rolled back, so failures are never cached and a retry re-evaluates.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .errors import ApiError
from .models import IdempotencyKey

RETENTION = timedelta(days=7)
REPLAY_HEADER = "Idempotent-Replayed"


def request_hash(method: str, path: str, body: BaseModel) -> str:
    canonical = json.dumps(
        {"method": method, "path": path, "body": body.model_dump(mode="json")},
        sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _claim(db: Session, tenant: str, key: str, method: str, path: str, digest: str) -> bool:
    stmt = (
        insert(IdempotencyKey)
        .values(tenant_id=tenant, key=key, method=method, path=path, request_hash=digest)
        .on_conflict_do_nothing(index_elements=["tenant_id", "key"])
        .returning(IdempotencyKey.key)
    )
    return db.execute(stmt).first() is not None


def run_idempotent(
    db: Session,
    *,
    tenant: str,
    key: str,
    method: str,
    path: str,
    body: BaseModel,
    status_code: int,
    handler: Callable[[], BaseModel],
) -> JSONResponse:
    digest = request_hash(method, path, body)
    if not _claim(db, tenant, key, method, path, digest):
        existing = db.get(IdempotencyKey, (tenant, key), populate_existing=True)
        if existing is not None and existing.created_at < datetime.now(UTC) - RETENTION:
            db.execute(delete(IdempotencyKey).where(
                IdempotencyKey.tenant_id == tenant, IdempotencyKey.key == key))
            existing = None if _claim(db, tenant, key, method, path, digest) else existing
        if existing is not None:
            stored_hash, stored_status = existing.request_hash, existing.status_code
            stored_body = existing.response
            db.rollback()
            if stored_hash != digest:
                raise ApiError(409, "idempotency_conflict",
                               "Idempotency-Key was already used with a different request",
                               {"key": key})
            if stored_status is None:  # defensive: should be impossible after commit
                raise ApiError(409, "idempotency_conflict", "Request with this key is still in progress")
            return JSONResponse(stored_body, status_code=stored_status, headers={REPLAY_HEADER: "true"})

    try:
        result = handler()
        payload = result.model_dump(mode="json")
        db.execute(
            update(IdempotencyKey)
            .where(IdempotencyKey.tenant_id == tenant, IdempotencyKey.key == key)
            .values(status_code=status_code, response=payload)
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return JSONResponse(payload, status_code=status_code)
