"""WhatsApp Business API client — Meta Cloud API v20."""

import logging

import httpx

from core.config import get_settings

logger = logging.getLogger(__name__)

_GRAPH_BASE = "https://graph.facebook.com/v20.0"


def _headers() -> dict:
    settings = get_settings()
    return {
        "Authorization": f"Bearer {settings.whatsapp_access_token}",
        "Content-Type": "application/json",
    }


async def send_text(to: str, text: str) -> bool:
    """Send a text message to a WhatsApp number."""
    settings = get_settings()
    if not settings.whatsapp_phone_number_id or not settings.whatsapp_access_token:
        logger.warning("WhatsApp not configured — skipping send to %s", to)
        return False

    url = f"{_GRAPH_BASE}/{settings.whatsapp_phone_number_id}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"body": text[:4096]},
    }
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, json=payload, headers=_headers())
        if resp.status_code not in (200, 201):
            logger.error("WhatsApp send failed %s: %s", resp.status_code, resp.text[:300])
            return False
        return True
    except Exception as exc:
        logger.error("WhatsApp send error: %s", exc)
        return False


async def mark_read(message_id: str) -> None:
    """Mark a received WhatsApp message as read (shows double blue tick)."""
    settings = get_settings()
    if not settings.whatsapp_phone_number_id or not settings.whatsapp_access_token:
        return

    url = f"{_GRAPH_BASE}/{settings.whatsapp_phone_number_id}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": message_id,
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(url, json=payload, headers=_headers())
    except Exception as exc:
        logger.warning("mark_read failed: %s", exc)
