"""Cron dispatcher — claims due agent actions and sends via configured channels.

Architecture (per-channel idempotency):

  • An AgentAction has payload.channels: list[str] e.g. ["push", "whatsapp"]
  • payload.delivered_via maps channel → {sent_at, ok, error?, message_id?}
  • This worker iterates the action's `channels` (skipping "push" which is
    Socket.IO and only the in-process poller can do), and for each channel
    NOT yet present in delivered_via, calls the channel's send().
  • After all worker-handled channels have a delivered_via entry, status is
    set to 'delivered' (the in-process poller flips it to delivered too if
    only "push" was needed and it fired).

This worker is safe to run concurrently with the in-process poller — they
write to disjoint keys in delivered_via and use the same status update guard.

Run as a one-shot Cloud Run Job:
    python -m apps.cron.main tick
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from core.db import run_query, run_write

from apps.cron.channels import CHANNEL_SENDERS

logger = logging.getLogger(__name__)


# ─── Worker-handled channels ──────────────────────────────────────────────────
# "push" is intentionally excluded — only the in-process notification_poller
# can emit Socket.IO. The worker handles everything else.
WORKER_CHANNELS = {"whatsapp", "email"}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _safe_load_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}


# ─── User lookup ─────────────────────────────────────────────────────────────

async def _load_user(user_id: str) -> dict[str, Any]:
    """Fetch contact info needed by channel senders. Returns {} if not found."""
    rows = await run_query(
        """
        MATCH (u:User {id: $uid})
        RETURN u.id AS id,
               u.email AS email,
               u.phone_number AS phone_number,
               u.name AS name
        """,
        {"uid": user_id},
    )
    if not rows:
        return {}
    r = rows[0]
    return {
        "id": r.get("id"),
        "email": r.get("email"),
        "phone_number": r.get("phone_number"),
        "name": r.get("name"),
    }


# ─── Action queries ──────────────────────────────────────────────────────────

async def _fetch_due_actions(limit: int = 100) -> list[dict[str, Any]]:
    """Return AgentActions whose deliver_at has passed and that need worker-handled channels.

    Filters out:
      - silent visibility (those are auto-applied graph mutations, not notifications)
      - cancelled / responded / dismissed actions
      - actions whose payload doesn't include any worker-handled channel
    """
    now = _now_iso()
    rows = await run_query(
        """
        MATCH (a:AgentAction)
        WHERE a.deliver_at <= $now
          AND a.status IN ['pending', 'delivering']
          AND a.visibility <> 'silent'
        RETURN a
        ORDER BY a.deliver_at ASC
        LIMIT $limit
        """,
        {"now": now, "limit": limit},
    )

    out: list[dict[str, Any]] = []
    for row in rows:
        a = dict(row["a"])
        payload = _safe_load_payload(a.get("payload"))
        channels: list[str] = payload.get("channels") or ["push"]
        # Only keep actions that have at least one worker-handled channel
        if not any(c in WORKER_CHANNELS for c in channels):
            continue
        a["_payload"] = payload
        a["_channels"] = channels
        out.append(a)
    return out


async def _persist_delivery(
    action_id: str,
    payload: dict[str, Any],
    delivered_via: dict[str, dict[str, Any]],
    *,
    mark_delivered: bool,
) -> None:
    """Write the updated payload back. If mark_delivered, flip status."""
    payload = {**payload, "delivered_via": delivered_via}
    set_clauses = ["a.payload = $payload", "a.updated_at = $now"]
    params: dict[str, Any] = {
        "id": action_id,
        "payload": json.dumps(payload, ensure_ascii=False),
        "now": _now_iso(),
    }
    if mark_delivered:
        # Only flip status if it's still pending/delivering — never overwrite
        # a 'responded' or 'dismissed' that the user/poller may have set.
        set_clauses.append(
            "a.status = CASE WHEN a.status IN ['pending', 'delivering'] THEN 'delivered' ELSE a.status END"
        )
        set_clauses.append("a.delivered_at = coalesce(a.delivered_at, $now)")

    cypher = "MATCH (a:AgentAction {id: $id}) SET " + ", ".join(set_clauses)
    await run_write(cypher, params)


# ─── Per-action runner ───────────────────────────────────────────────────────

async def _dispatch_one(action: dict[str, Any]) -> dict[str, str]:
    """Send all worker-handled channels for one action that haven't been sent yet.

    Returns a small report: {channel: 'sent'|'skipped'|'error: ...'}.
    """
    action_id = action.get("id", "")
    user_id = action.get("user_id", "")
    payload: dict[str, Any] = action["_payload"]
    channels: list[str] = action["_channels"]
    delivered_via: dict[str, dict[str, Any]] = dict(payload.get("delivered_via") or {})

    user = await _load_user(user_id) if user_id else {}
    report: dict[str, str] = {}

    for ch in channels:
        if ch not in WORKER_CHANNELS:
            # 'push' is handled in-process; ignore here
            continue
        if ch in delivered_via and delivered_via[ch].get("ok"):
            report[ch] = "skipped"
            continue
        sender = CHANNEL_SENDERS.get(ch)
        if not sender:
            report[ch] = "no sender"
            continue
        result = await sender(action, user)
        delivered_via[ch] = result
        report[ch] = "sent" if result.get("ok") else f"error: {result.get('error', 'unknown')}"

    # Decide if we can mark the whole action delivered. We mark delivered when:
    #   1. Every channel the agent asked for has either:
    #      - a successful delivered_via entry, OR
    #      - is "push" (which we don't handle here — the in-process poller does)
    # If "push" is in channels but the in-process poller hasn't fired yet,
    # we still mark delivered if all worker channels succeeded — push is best-effort.
    worker_channels_for_action = [c for c in channels if c in WORKER_CHANNELS]
    all_worker_ok = all(delivered_via.get(c, {}).get("ok") for c in worker_channels_for_action)

    await _persist_delivery(
        action_id,
        payload,
        delivered_via,
        mark_delivered=all_worker_ok,
    )
    return report


# ─── Public entrypoint ───────────────────────────────────────────────────────

async def tick(limit: int = 100) -> dict[str, Any]:
    """One pass: claim + dispatch all due actions for worker-handled channels.

    Returns a summary dict for logging.
    """
    started_at = _now_iso()
    actions = await _fetch_due_actions(limit=limit)
    if not actions:
        return {"started_at": started_at, "processed": 0, "results": []}

    results: list[dict[str, Any]] = []
    for action in actions:
        try:
            report = await _dispatch_one(action)
            results.append({"id": action.get("id"), "report": report})
        except Exception as exc:
            logger.exception("Cron dispatch failed for action %s", action.get("id"))
            results.append({"id": action.get("id"), "error": str(exc)})

    summary = {
        "started_at": started_at,
        "finished_at": _now_iso(),
        "processed": len(actions),
        "results": results,
    }
    logger.info("Cron dispatcher: %d actions processed", len(actions))
    return summary


# ─── Nightly reflection trigger ──────────────────────────────────────────────

async def nightly_reflection(window_days: int = 14, limit: int = 200) -> dict[str, Any]:
    """Kick off a deep reflection for users active in the last N days.

    Reads UserContext / UserModel as a fallback when the activity edge isn't
    present (older accounts).
    """
    started_at = _now_iso()
    rows = await run_query(
        """
        MATCH (u:User)
        OPTIONAL MATCH (u)-[:HAS_INTERACTION]->(i:InteractionEvent)
        WITH u, max(i.timestamp) AS last_seen
        WHERE last_seen IS NOT NULL
          AND last_seen >= datetime() - duration({days: $days})
        RETURN u.id AS user_id
        LIMIT $limit
        """,
        {"days": window_days, "limit": limit},
    )
    if not rows:
        rows = await run_query(
            "MATCH (m:UserModel) RETURN m.user_id AS user_id LIMIT $limit",
            {"limit": limit},
        )

    user_ids = [r["user_id"] for r in rows if r.get("user_id")]
    triggered = 0
    failures = 0
    if user_ids:
        # Lazy import — organizer pulls in heavy chat / LLM deps.
        from apps.ai.services.organizer import run_reflection_cycle
        for uid in user_ids:
            try:
                await run_reflection_cycle(uid, depth="deep")
                triggered += 1
            except Exception as exc:
                logger.warning("Nightly reflection failed for %s: %s", uid, exc)
                failures += 1

    summary = {
        "started_at": started_at,
        "finished_at": _now_iso(),
        "users": len(user_ids),
        "triggered": triggered,
        "failures": failures,
    }
    logger.info("Nightly reflection complete: %s", summary)
    return summary
