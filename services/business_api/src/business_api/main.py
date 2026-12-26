from fastapi import Depends, FastAPI

from .deps import require_service_key
from .errors import install_error_handlers
from .routers import admin, customers, emails, orders, products, refunds, reships, tickets

app = FastAPI(title="ShipRight business-api", version="0.1.0")
install_error_handlers(app)


@app.get("/healthz", tags=["health"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}


_protected = [Depends(require_service_key)]
for r in (customers, orders, products, refunds, reships, tickets, emails):
    app.include_router(r.router, dependencies=_protected)
app.include_router(admin.router)
