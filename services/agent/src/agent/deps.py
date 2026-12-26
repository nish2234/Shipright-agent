from typing import Annotated

from fastapi import Depends, Header

from .config import Settings, get_settings
from .errors import ApiError


def require_admin_key(
    settings: Annotated[Settings, Depends(get_settings)],
    x_admin_key: Annotated[str | None, Header()] = None,
) -> None:
    if settings.admin_api_key and x_admin_key != settings.admin_api_key:
        raise ApiError(401, "unauthorized", "Missing or invalid X-Admin-Key")
