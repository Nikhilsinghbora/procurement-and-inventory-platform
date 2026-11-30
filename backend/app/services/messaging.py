"""Outbound channel adapters. Only email has an integration today; WhatsApp/phone/portal are
MANUAL until Apex selects providers (FRD §8) — the employee sends and confirms in the app."""

import logging
import smtplib
from email.message import EmailMessage

from app.core.config import get_settings

log = logging.getLogger("apex.messaging")

# Test hook / "log" backend: messages sent in-process are appended here.
OUTBOX: list[dict] = []


class SendError(Exception):
    pass


def send_email(to: str, subject: str, body: str) -> str:
    """Send one email. Returns a provider message id."""
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = s.email_from
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if s.email_backend == "smtp":
        try:
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
                if s.smtp_starttls:
                    smtp.starttls()
                if s.smtp_user:
                    smtp.login(s.smtp_user, s.smtp_password or "")
                smtp.send_message(msg)
        except (OSError, smtplib.SMTPException) as e:
            raise SendError(str(e)) from e
    else:
        log.info("email (log backend) to=%s subject=%s", to, subject)
    OUTBOX.append({"to": to, "subject": subject, "body": body})
    return msg.get("Message-ID") or f"log-{len(OUTBOX)}"
