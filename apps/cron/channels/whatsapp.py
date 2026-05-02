"""WhatsApp sender — Meta Cloud API.

Uses the v19.0 messages endpoint. Requires:
  WHATSAPP_ACCESS_TOKEN     — long-lived access token (Meta business)
  WHATSAPP_PHONE_NUMBER_ID  — the sending number's ID (not the phone digits)
  WHATSAPP_API_VERSION      — optional override (default 'v19.0')

The user's `phone_number` is read from the User node (E.164 with leading '+',
e.g. +5491155667788). If the user has no phone number stored, send is a no-op
returning ok=False with a clear error.

Message format: a plain text body. For richer interactive buttons, switch to
template messages later.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import httpx

from core.config import get_settings

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _format_text(action: dict[str, Any]) -> str:
    title = action.get("title", "").strip()
    description = action.get("description", "").strip()
    if title and description:
        return f"*{title}*\n\n{description}"
    return title or description or "Tienes una notificación de Latzu."


async def send(action: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    token = settings.whatsapp_access_token
    phone_number_id = settings.whatsapp_phone_number_id

    if not token or not phone_number_id:
        return {"ok": False, "error": "WhatsApp not configured", "sent_at": _now_iso()}

    to = (user.get("phone_number") or "").strip()
    if not to:
        return {"ok": False, "error": "User has no phone_number", "sent_at": _now_iso()}

    # Meta API expects no leading '+' in the 'to' field.
    to_clean = to.lstrip("+")

    api_version = settings.whatsapp_api_version or "v19.0"
    url = f"https://graph.facebook.com/{api_version}/{phone_number_id}/messages"

    payload = {
        "messaging_product": "whatsapp",
        "to": to_clean,
        "type": "text",
        "text": {"body": _format_text(action)[:4096]},
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            res = await client.post(url, json=payload, headers=headers)
        if res.status_code >= 400:
            body = res.text[:300]
            logger.warning("WhatsApp send failed (%s) for action %s: %s",
                           res.status_code, action.get("id"), body)
            return {"ok": False, "error": f"HTTP {res.status_code}: {body}", "sent_at": _now_iso()}
        data = res.json()
        message_id = (
            data.get("messages", [{}])[0].get("id")
            if data.get("messages") else None
        )
        return {"ok": True, "message_id": message_id, "sent_at": _now_iso()}
    except Exception as exc:
        logger.exception("WhatsApp send raised for action %s", action.get("id"))
        return {"ok": False, "error": str(exc), "sent_at": _now_iso()}
