"""Email sender — SMTP.

Plain-text email via stdlib smtplib (works with Gmail, Brevo, Mailgun,
SendGrid SMTP, etc). Requires:
  SMTP_HOST
  SMTP_PORT       (default 587)
  SMTP_USER
  SMTP_PASSWORD
  SMTP_FROM       — From: header (e.g. 'Latzu <noreply@latzu.com>')
  SMTP_USE_TLS    — 'true' (default) for STARTTLS; 'false' for plain

If the user has no `email`, send is a no-op returning ok=False.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Any

from core.config import get_settings

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _build_message(action: dict[str, Any], user: dict[str, Any], from_addr: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = user.get("email", "")
    title = action.get("title", "").strip() or "Notificación de Latzu"
    msg["Subject"] = title[:200]
    description = action.get("description", "").strip()
    body_lines = [title]
    if description:
        body_lines.extend(["", description])
    payload = action.get("payload") or {}
    if isinstance(payload, dict):
        kind = payload.get("kind")
        if kind:
            body_lines.extend(["", f"— Tipo: {kind}"])
        scheduled_at = action.get("deliver_at")
        if scheduled_at:
            body_lines.extend([f"— Programado: {scheduled_at}"])
    body_lines.extend(["", "—", "Latzu · tu enciclopedia"])
    msg.set_content("\n".join(body_lines))
    return msg


def _send_sync(host: str, port: int, user: str, password: str, use_tls: bool, msg: EmailMessage) -> None:
    """Blocking send — runs in a thread via asyncio.to_thread."""
    if use_tls:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls()
            if user and password:
                smtp.login(user, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            if user and password:
                smtp.login(user, password)
            smtp.send_message(msg)


async def send(action: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    host = settings.smtp_host
    port = settings.smtp_port
    smtp_user = settings.smtp_user
    smtp_password = settings.smtp_password
    from_addr = settings.smtp_from or "Latzu <no-reply@latzu.app>"
    use_tls = (settings.smtp_use_tls or "true").lower() == "true"

    if not host:
        return {"ok": False, "error": "SMTP not configured", "sent_at": _now_iso()}

    to = (user.get("email") or "").strip()
    if not to:
        return {"ok": False, "error": "User has no email", "sent_at": _now_iso()}

    msg = _build_message(action, user, from_addr)

    try:
        await asyncio.to_thread(_send_sync, host, port, smtp_user, smtp_password, use_tls, msg)
        return {"ok": True, "sent_at": _now_iso()}
    except Exception as exc:
        logger.exception("Email send raised for action %s", action.get("id"))
        return {"ok": False, "error": str(exc), "sent_at": _now_iso()}
