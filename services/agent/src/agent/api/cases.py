import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from .. import pipeline
from ..errors import ApiError
from ..store import CaseStore, get_store
from .schemas import CaseDetail, CaseStatus, CaseSummary, ReviewRequest

router = APIRouter(prefix="/v1/cases", tags=["cases"])

Store = Annotated[CaseStore, Depends(get_store)]


@router.get("", response_model=list[CaseSummary])
async def list_cases(
    store: Store,
    tenant_id: str | None = None,
    status: Annotated[list[CaseStatus] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
):
    return await asyncio.to_thread(store.list_cases, tenant_id=tenant_id, statuses=status, limit=limit)


@router.get("/{case_id}", response_model=CaseDetail)
async def get_case(case_id: str, store: Store):
    case = await asyncio.to_thread(store.get_case, case_id)
    if case is None:
        raise ApiError(404, "not_found", "Case not found")
    return case


@router.post("/{case_id}/review", response_model=CaseDetail)
async def review_case(case_id: str, req: ReviewRequest,
                      deps: Annotated[pipeline.PipelineDeps, Depends(pipeline.get_deps)]):
    """approve → re-check guard with fresh facts → execute → reply. See docs/API.md §4.5."""
    return await pipeline.run_review(case_id, req, deps)
