from fastapi import APIRouter

from .. import ops
from ..deps import DB, IdempotencyKey, TenantId
from ..idempotency import run_idempotent
from ..schemas import Email, EmailCreate

router = APIRouter(prefix="/v1/emails", tags=["emails"])


@router.post("", response_model=Email, status_code=201)
def send_email(body: EmailCreate, tenant: TenantId, key: IdempotencyKey, db: DB):
    """Records in emails_outbox; also delivers via SMTP (MailHog) when SMTP_HOST is set."""
    return run_idempotent(
        db, tenant=tenant, key=key, method="POST", path="/v1/emails", body=body, status_code=201,
        handler=lambda: ops.send_email(db, tenant, body),
    )
