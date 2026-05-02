"""Out-of-process channel senders.

Each channel exposes:
    async def send(action: dict, user: dict) -> dict
        Returns: {ok: bool, error?: str, message_id?: str, sent_at: ISO}

Channel handlers MUST be safe to call multiple times for the same action —
the dispatcher checks payload.delivered_via before invoking, but the channel
itself should also tolerate retries (e.g., WhatsApp message dedupe).
"""

from datetime import UTC, datetime
from typing import Any, Awaitable, Callable

from .email import send as send_email
from .whatsapp import send as send_whatsapp

# Channel name → handler
ChannelSender = Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]

CHANNEL_SENDERS: dict[str, ChannelSender] = {
    "email": send_email,
    "whatsapp": send_whatsapp,
}


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


__all__ = ["CHANNEL_SENDERS", "ChannelSender", "now_iso"]
