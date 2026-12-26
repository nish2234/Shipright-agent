from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends

from ..config import Settings, get_settings
from ..deps import require_admin_key
from ..store import CaseStore, get_store

router = APIRouter(prefix="/v1/admin", tags=["admin"], dependencies=[Depends(require_admin_key)])


def get_resetter(store: Annotated[CaseStore, Depends(get_store)],
                 settings: Annotated[Settings, Depends(get_settings)]) -> Callable[[], None]:
    """What a reset clears: all cases; in demo mode the whole in-memory demo world (business data
    back to the fresh demo personas + all cases)."""
    if settings.demo_mode:
        from ..devtools.demo import get_world

        return get_world().reset
    return store.reset


@router.post("/reset")
def reset_cases(reset: Annotated[Callable[[], None], Depends(get_resetter)]) -> dict[str, bool]:
    """Delete all cases (evals). Demo mode: also restore the demo business data."""
    reset()
    return {"reset": True}
