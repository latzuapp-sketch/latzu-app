"""Background notification poller — delivers FocusSignals via Socket.IO.

Runs every 60 seconds. Finds FocusSignal nodes where:
  - status = 'pending'
  - deliver_at <= now

Emits each due signal to the user's Socket.IO room (`user_{user_id}`) and
marks it as 'delivered' in Neo4j so it isn't re-sent.

The poller is started in the FastAPI lifespan and uses the shared socketio.AsyncServer
instance passed in at startup.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from core.db import run_query, run_write

logger = logging.getLogger(__name__)

_POLL_INTERVAL_SECONDS = 60
_poller_task: asyncio.Task | None = None


async def start_notification_poller(sio) -> None:
    """Launch the background poller. Safe to call multiple times (no-op if running)."""
    global _poller_task
    if _poller_task and not _poller_task.done():
        return
    _poller_task = asyncio.create_task(_poll_loop(sio))
    logger.info("Notification poller started (interval=%ds)", _POLL_INTERVAL_SECONDS)


async def stop_notification_poller() -> None:
    global _poller_task
    if _poller_task and not _poller_task.done():
        _poller_task.cancel()
        try:
            await _poller_task
        except asyncio.CancelledError:
            pass
    _poller_task = None
    logger.info("Notification poller stopped")


async def _poll_loop(sio) -> None:
    while True:
        try:
            await _deliver_due_signals(sio)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("Notification poller error: %s", exc)
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)


async def _deliver_due_signals(sio) -> None:
    now = datetime.now(UTC).isoformat()
    rows = await run_query(
        """
        MATCH (f:FocusSignal)
        WHERE f.status = 'pending' AND f.deliver_at <= $now
        RETURN f
        LIMIT 50
        """,
        {"now": now},
    )

    if not rows:
        return

    delivered = 0
    for row in rows:
        signal = dict(row["f"])
        user_id = signal.get("user_id")
        signal_id = signal.get("id")
        if not user_id or not signal_id:
            continue

        try:
            await sio.emit(
                "focus_signal",
                {
                    "id": signal_id,
                    "message": signal.get("message", ""),
                    "type": signal.get("type", "reminder"),
                    "deliverAt": signal.get("deliver_at"),
                    "context": signal.get("context"),
                    "relatedNodeIds": signal.get("related_node_ids") or [],
                    "actionPayload": signal.get("action_payload"),
                },
                room=f"user_{user_id}",
            )

            await run_write(
                "MATCH (f:FocusSignal {id: $id}) "
                "SET f.status = 'delivered', f.delivered_at = $now",
                {"id": signal_id, "now": now},
            )
            delivered += 1
        except Exception as exc:
            logger.warning("Failed to deliver signal %s to user %s: %s", signal_id, user_id, exc)

    if delivered:
        logger.info("Delivered %d focus signals via Socket.IO", delivered)
