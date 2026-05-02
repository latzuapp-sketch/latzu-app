"""Background notification poller — handles the 'push' (Socket.IO) channel.

Runs every 60 seconds while the API container is up. Finds due AgentActions
that include 'push' in their payload.channels and emits them to the user's
Socket.IO room.

Per-channel idempotency:
  - Each action carries payload.channels (e.g. ['push', 'whatsapp'])
  - payload.delivered_via tracks per-channel delivery (channel → {sent_at, ok, ...})
  - This poller writes only the 'push' entry; the standalone cron worker
    (apps.cron.dispatcher) writes whatsapp/email entries.
  - Status flips to 'delivered' once every channel in payload.channels has a
    successful delivered_via entry.

If the API container is scaled to zero, this poller doesn't run — but the
out-of-process cron worker still delivers whatsapp/email on schedule, so the
user receives notifications anyway. When the user opens the app, useAgentActions
shows pending actions reload-on-open.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from core.db import run_query, run_write

logger = logging.getLogger(__name__)

_POLL_INTERVAL_SECONDS = 60
_poller_task: asyncio.Task | None = None


def _safe_load_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}


async def start_notification_poller(sio) -> None:
    """Launch the background poller. Safe to call multiple times (no-op if running)."""
    global _poller_task
    if _poller_task and not _poller_task.done():
        return
    _poller_task = asyncio.create_task(_poll_loop(sio))
    logger.info("Notification poller started (interval=%ds, channel=push)", _POLL_INTERVAL_SECONDS)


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
    """Emit due actions on the 'push' channel and update delivered_via."""
    now = datetime.now(UTC).isoformat()
    rows = await run_query(
        """
        MATCH (a:AgentAction)
        WHERE a.status IN ['pending', 'delivering']
          AND a.deliver_at <= $now
          AND a.visibility <> 'silent'
        RETURN a
        LIMIT 50
        """,
        {"now": now},
    )

    if not rows:
        return

    delivered_count = 0
    for row in rows:
        action = dict(row["a"])
        user_id = action.get("user_id")
        action_id = action.get("id")
        if not user_id or not action_id:
            continue

        payload = _safe_load_payload(action.get("payload"))
        channels: list[str] = payload.get("channels") or ["push"]
        delivered_via: dict[str, dict[str, Any]] = dict(payload.get("delivered_via") or {})

        # Skip actions that don't include 'push' in their channels — those
        # are handled exclusively by the cron worker (whatsapp/email).
        if "push" not in channels:
            continue

        # Idempotency: don't re-emit if 'push' already delivered.
        if delivered_via.get("push", {}).get("ok"):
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
            delivered_via["push"] = {"ok": True, "sent_at": now}
            delivered_count += 1
        except Exception as exc:
            logger.warning("Failed to push action %s to user %s: %s", action_id, user_id, exc)
            delivered_via["push"] = {"ok": False, "sent_at": now, "error": str(exc)}

        # Decide whether all configured channels are now done so we can flip
        # status. Push is "fire and forget" — we count its emit as "ok" even
        # if no client was connected (the user will see it on reload).
        all_done = all(delivered_via.get(c, {}).get("ok") for c in channels)

        new_payload = {**payload, "delivered_via": delivered_via}
        set_clauses = ["a.payload = $payload", "a.updated_at = $now"]
        params: dict[str, Any] = {
            "id": action_id,
            "payload": json.dumps(new_payload, ensure_ascii=False),
            "now": now,
        }
        if all_done:
            set_clauses.append(
                "a.status = CASE WHEN a.status IN ['pending', 'delivering'] THEN 'delivered' ELSE a.status END"
            )
            set_clauses.append("a.delivered_at = coalesce(a.delivered_at, $now)")

        await run_write(
            "MATCH (a:AgentAction {id: $id}) SET " + ", ".join(set_clauses),
            params,
        )

    if delivered_count:
        logger.info("Pushed %d agent actions via Socket.IO", delivered_count)
