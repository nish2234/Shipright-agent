"""Optional SMTP delivery. biz.emails_outbox is the source of truth; SMTP (MailHog) is a bonus."""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from .config import get_settings

log = logging.getLogger(__name__)


def deliver(to: str, subject: str, body: str) -> str | None:
    """Returns None on success (or when SMTP is disabled), else an error message."""
    s = get_settings()
    if not s.smtp_host:
        return None
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s.smtp_from, to, subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=5) as smtp:
            smtp.send_message(msg)
    except (OSError, smtplib.SMTPException) as e:
        log.warning("SMTP delivery failed: %s", e)
        return f"smtp delivery failed: {e}"
    return None
