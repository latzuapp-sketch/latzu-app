"""Background notification poller — delivers AgentActions via Socket.IO.

Runs every 60 seconds. Finds AgentAction nodes where:
  - status = 'pending'
  - deliver_at <= now
  - visibility != 'silent'  (silent actions are auto-applied, never delivered)

Emits each due action to the user's Socket.IO room (`user_{user_id}`) and
flips status to 'delivered' so it isn't re-sent.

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
            await _deliver_due_actions(sio)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("Notification poller error: %s", exc)
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)


async def _deliver_due_actions(sio) -> None:
    now = datetime.now(UTC).isoformat()
    rows = await run_query(
        """
        MATCH (a:AgentAction)
        WHERE a.status = 'pending' AND a.deliver_at <= $now AND a.visibility <> 'silent'
        RETURN a
        LIMIT 50
        """,
        {"now": now},
    )

    if not rows:
        return

    delivered = 0
    for row in rows:
        action = dict(row["a"])
        user_id = action.get("user_id")
        action_id = action.get("id")
        if not user_id or not action_id:
            continue

        try:
            await sio.emit(
                "agent_action",
                {
                    "id": action_id,
                    "type": action.get("type", "reminder"),
                    "title": action.get("title", ""),
                    "description": action.get("description", ""),
                    "payload": action.get("payload"),
                    "visibility": action.get("visibility", "ambient"),
                    "requiresResponse": bool(action.get("requires_response", False)),
                    "responseOptions": action.get("response_options") or "[]",
                    "deliverAt": action.get("deliver_at"),
                    "relatedNodeIds": action.get("related_node_ids") or "[]",
                },
                room=f"user_{user_id}",
            )

            await run_write(
                "MATCH (a:AgentAction {id: $id}) "
                "SET a.status = 'delivered', a.delivered_at = $now, a.updated_at = $now",
                {"id": action_id, "now": now},
            )
            delivered += 1
        except Exception as exc:
            logger.warning("Failed to deliver action %s to user %s: %s", action_id, user_id, exc)

    if delivered:
        logger.info("Delivered %d agent actions via Socket.IO", delivered)
