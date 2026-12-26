import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from ..config import get_settings
from ..errors import ApiError

router = APIRouter(prefix="/v1/evals", tags=["evals"])


@router.get("/latest")
def latest_report() -> dict[str, Any]:
    path = Path(get_settings().tenants_dir).parent / "evals" / "reports" / "latest.json"
    if not path.is_file():
        raise ApiError(404, "not_found", "No eval report yet. Run `make eval`.")
    return json.loads(path.read_text())
