"""Scheduler — time-based events the agent (or the user) can put on the calendar.

A `ScheduledEvent` is stored as an `:AgentAction` with `type='scheduled_event'`
so the existing notification poller delivers it via Socket.IO when its
`deliver_at` arrives. This keeps the moving parts to a minimum:

  • Agent / user creates a ScheduledEvent → row in Neo4j with deliver_at = T
  • Cloud Scheduler pings /api/cron/tick every minute
  • The cron endpoint runs the same drain the in-process poller runs
  • At T, poller emits "agent_action" Socket.IO event in the user's room
  • Frontend listens, shows the notification (and may auto-open something)

Event kinds (free-form, used by the UI to pick an icon + behavior):
  • study_session   — "Time to study X for N minutes"
  • review_session  — "Time to review your due flashcards"
  • focus_block     — "Deep work block on Y"
  • reminder        — "Don't forget Z"
  • check_in        — "How is the goal going?"
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from core.db import run_query, run_write

logger = logging.getLogger(__name__)


# ─── Constants ────────────────────────────────────────────────────────────────

EVENT_KINDS = {
    "study_session",
    "review_session",
    "focus_block",
    "reminder",
    "check_in",
}

# Delivery channels the agent can request — these are ACTIVE notification
# channels (something pushed to the user outside the app). Every action is
# always visible in the in-app bell when the user opens the app, regardless
# of channels: that surface is automatic.
#
#   whatsapp  — Meta Cloud API   (handled by the standalone cron worker)
#   email     — SMTP             (handled by the standalone cron worker)
VALID_CHANNELS = {"whatsapp", "email"}
DEFAULT_CHANNELS: list[str] = []  # by default: in-app only, no active push

DEFAULT_DURATION_MIN = 25  # one Pomodoro
MAX_DURATION_MIN = 240


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_iso(value: str) -> datetime:
    """Parse an ISO datetime, accepting both naive ('Z'-less) and aware forms."""
    cleaned = value.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO datetime: {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _row_to_event(row: dict[str, Any]) -> dict[str, Any]:
    a = dict(row["a"])
    payload_raw = a.get("payload") or "{}"
    try:
        payload = json.loads(payload_raw) if isinstance(payload_raw, str) else payload_raw
    except json.JSONDecodeError:
        payload = {}
    return {
        "id": a.get("id"),
        "user_id": a.get("user_id"),
        "kind": payload.get("kind", "reminder"),
        "title": a.get("title", ""),
        "description": a.get("description", ""),
        "scheduled_at": a.get("deliver_at"),
        "duration_minutes": payload.get("duration_minutes"),
        "reminder_minutes_before": payload.get("reminder_minutes_before"),
        "status": a.get("status", "pending"),
        "created_by": payload.get("created_by", "agent"),
        "related_target_id": payload.get("related_target_id"),
        "snoozed_count": payload.get("snoozed_count", 0),
        "channels": payload.get("channels", DEFAULT_CHANNELS),
        "delivered_via": payload.get("delivered_via", {}),
        "created_at": a.get("created_at"),
        "updated_at": a.get("updated_at"),
        "delivered_at": a.get("delivered_at"),
    }


def _normalize_channels(raw: list[str] | None) -> list[str]:
    """Validate + dedupe channels. Silently drops unknown values (incl. 'push')."""
    if not raw:
        return list(DEFAULT_CHANNELS)
    out: list[str] = []
    for c in raw:
        c = c.strip().lower()
        if c in VALID_CHANNELS and c not in out:
            out.append(c)
    return out  # may legitimately be empty (in-app only)


# ─── Public API ──────────────────────────────────────────────────────────────

async def schedule_event(
    user_id: str,
    kind: str,
    title: str,
    when_iso: str,
    *,
    description: str = "",
    duration_minutes: int | None = None,
    reminder_minutes_before: int | None = None,
    related_target_id: str | None = None,
    created_by: str = "agent",
    channels: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist a ScheduledEvent (as an AgentAction) and return it.

    Idempotent at the row level via uuid; callers that want dedupe should
    check existing events first via `list_upcoming`.

    `metadata` is a free-form dict merged into the payload; reserved keys
    used by the scheduler itself (kind, duration_minutes, related_target_id,
    created_by, snoozed_count, channels, delivered_via, reminder_minutes_before)
    are protected — caller-supplied values for those keys are ignored. Use
    metadata to attach domain-specific context like `{"task_id": ..., "plan_id": ...}`.
    """
    if kind not in EVENT_KINDS:
        raise ValueError(f"Unknown event kind {kind!r}. Expected one of {sorted(EVENT_KINDS)}")
    if duration_minutes is not None:
        duration_minutes = max(1, min(MAX_DURATION_MIN, int(duration_minutes)))
    else:
        duration_minutes = DEFAULT_DURATION_MIN

    when_dt = _parse_iso(when_iso)
    now_dt = datetime.now(UTC)
    if when_dt < now_dt - timedelta(minutes=1):
        # Refuse to backdate past events
        raise ValueError("Cannot schedule an event in the past.")

    event_id = str(uuid.uuid4())
    chosen_channels = _normalize_channels(channels)
    _RESERVED = {
        "kind", "duration_minutes", "reminder_minutes_before",
        "related_target_id", "created_by", "snoozed_count",
        "channels", "delivered_via",
    }
    extra_metadata: dict[str, Any] = {}
    if metadata:
        extra_metadata = {k: v for k, v in metadata.items() if k not in _RESERVED}
    payload = {
        "kind": kind,
        "duration_minutes": duration_minutes,
        "reminder_minutes_before": reminder_minutes_before,
        "related_target_id": related_target_id,
        "created_by": created_by,
        "snoozed_count": 0,
        "channels": chosen_channels,
        "delivered_via": {},
        **extra_metadata,
    }

    now_iso = _now_iso()

    # Tapping the body of a scheduled-event notification lands the user on the
    # task being studied (if known) so they go straight into the lesson; falls
    # back to the calendar view.
    target_route = (
        f"/brain/tasks/{extra_metadata['task_id']}"
        if extra_metadata.get("task_id")
        else "/brain/calendar"
    )

    await run_write(
        """
        CREATE (a:AgentAction {
          id: $id,
          user_id: $uid,
          type: 'scheduled_event',
          title: $title,
          description: $description,
          payload: $payload,
          visibility: 'inline',
          requires_response: true,
          response_options: $response_options,
          risk: 'low',
          status: 'pending',
          deliver_at: $deliver_at,
          target_route: $target_route,
          related_node_ids: '[]',
          created_at: $now,
          updated_at: $now
        })
        """,
        {
            "id": event_id,
            "uid": user_id,
            "title": title.strip()[:200],
            "description": description.strip()[:1000],
            "payload": json.dumps(payload, ensure_ascii=False),
            "response_options": json.dumps(
                [
                    {
                        "value": "start",
                        "label": "Empezar",
                        "action": "open_task",
                        "payload": {"task_id": extra_metadata.get("task_id")} if extra_metadata.get("task_id") else {},
                    },
                    {
                        "value": "snooze_1h",
                        "label": "+1 hora",
                        "action": "snooze",
                        "payload": {"hours": 1},
                    },
                    {
                        "value": "skip",
                        "label": "Saltar",
                        "action": "dismiss",
                        "payload": {},
                    },
                ]
            ),
            "deliver_at": when_dt.isoformat(),
            "target_route": target_route,
            "now": now_iso,
        },
    )

    logger.info(
        "Scheduled event %s for user=%s kind=%s at %s (created_by=%s)",
        event_id, user_id, kind, when_dt.isoformat(), created_by,
    )

    return {
        "id": event_id,
        "user_id": user_id,
        "kind": kind,
        "title": title.strip()[:200],
        "description": description.strip()[:1000],
        "scheduled_at": when_dt.isoformat(),
        "duration_minutes": duration_minutes,
        "reminder_minutes_before": reminder_minutes_before,
        "status": "pending",
        "created_by": created_by,
        "related_target_id": related_target_id,
        "snoozed_count": 0,
        "channels": chosen_channels,
        "delivered_via": {},
        "created_at": now_iso,
        "updated_at": now_iso,
        "delivered_at": None,
    }


async def list_upcoming(
    user_id: str,
    *,
    days_ahead: int = 7,
    include_past_unfired: bool = True,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return scheduled events for the user, soonest first.

    By default also returns events whose deliver_at has passed but were never
    fired (status still 'pending'), so the user can act on them late.
    """
    now = datetime.now(UTC)
    horizon = (now + timedelta(days=days_ahead)).isoformat()
    floor = "1970-01-01T00:00:00+00:00" if include_past_unfired else now.isoformat()

    rows = await run_query(
        """
        MATCH (a:AgentAction {user_id: $uid, type: 'scheduled_event'})
        WHERE a.status IN ['pending', 'delivered']
          AND a.deliver_at >= $floor
          AND a.deliver_at <= $horizon
        RETURN a
        ORDER BY a.deliver_at ASC
        LIMIT $limit
        """,
        {"uid": user_id, "floor": floor, "horizon": horizon, "limit": limit},
    )
    return [_row_to_event(r) for r in rows]


async def get_event(event_id: str, user_id: str) -> dict[str, Any] | None:
    rows = await run_query(
        "MATCH (a:AgentAction {id: $id, user_id: $uid, type: 'scheduled_event'}) RETURN a",
        {"id": event_id, "uid": user_id},
    )
    return _row_to_event(rows[0]) if rows else None


async def cancel_event(event_id: str, user_id: str) -> bool:
    """Mark an event as cancelled. Idempotent."""
    res = await run_query(
        """
        MATCH (a:AgentAction {id: $id, user_id: $uid, type: 'scheduled_event'})
        SET a.status = 'cancelled', a.updated_at = $now
        RETURN a.id AS id
        """,
        {"id": event_id, "uid": user_id, "now": _now_iso()},
    )
    return bool(res)


async def snooze_event(event_id: str, user_id: str, minutes: int = 15) -> dict[str, Any] | None:
    """Push the event's deliver_at forward by N minutes and re-arm it.

    Increments a snooze counter so the agent can learn how often a given
    event type gets snoozed (used later to calibrate scheduling).
    """
    minutes = max(1, min(60 * 24, int(minutes)))
    event = await get_event(event_id, user_id)
    if not event:
        return None

    new_deliver = _parse_iso(event["scheduled_at"]) + timedelta(minutes=minutes)
    if new_deliver <= datetime.now(UTC):
        new_deliver = datetime.now(UTC) + timedelta(minutes=minutes)

    payload_raw = await run_query(
        "MATCH (a:AgentAction {id: $id}) RETURN a.payload AS payload",
        {"id": event_id},
    )
    payload: dict[str, Any] = {}
    if payload_raw:
        try:
            payload = json.loads(payload_raw[0]["payload"] or "{}")
        except json.JSONDecodeError:
            payload = {}
    payload["snoozed_count"] = int(payload.get("snoozed_count", 0)) + 1
    payload["last_snooze_minutes"] = minutes

    await run_write(
        """
        MATCH (a:AgentAction {id: $id, user_id: $uid, type: 'scheduled_event'})
        SET a.deliver_at = $new_deliver,
            a.status = 'pending',
            a.payload = $payload,
            a.delivered_at = null,
            a.updated_at = $now
        """,
        {
            "id": event_id,
            "uid": user_id,
            "new_deliver": new_deliver.isoformat(),
            "payload": json.dumps(payload, ensure_ascii=False),
            "now": _now_iso(),
        },
    )

    return await get_event(event_id, user_id)


async def reschedule_event(
    event_id: str,
    user_id: str,
    new_when_iso: str,
    *,
    new_duration_minutes: int | None = None,
) -> dict[str, Any] | None:
    """Move an event to a new absolute time (drag-drop on the calendar).

    Unlike `snooze_event`, this does NOT increment the snooze counter — it's
    a deliberate user reschedule, not a delay. The event is re-armed
    (`status='pending'`, `delivered_at=null`) so the poller will fire it at
    its new time.

    Returns the updated event row, or None if no event matched.
    """
    new_dt = _parse_iso(new_when_iso)
    now_dt = datetime.now(UTC)
    if new_dt < now_dt - timedelta(minutes=1):
        raise ValueError("Cannot reschedule an event into the past.")

    event = await get_event(event_id, user_id)
    if not event:
        return None

    payload_raw = await run_query(
        "MATCH (a:AgentAction {id: $id}) RETURN a.payload AS payload",
        {"id": event_id},
    )
    payload: dict[str, Any] = {}
    if payload_raw:
        try:
            payload = json.loads(payload_raw[0]["payload"] or "{}")
        except json.JSONDecodeError:
            payload = {}

    if new_duration_minutes is not None:
        payload["duration_minutes"] = max(1, min(MAX_DURATION_MIN, int(new_duration_minutes)))

    await run_write(
        """
        MATCH (a:AgentAction {id: $id, user_id: $uid, type: 'scheduled_event'})
        SET a.deliver_at = $new_deliver,
            a.status = 'pending',
            a.payload = $payload,
            a.delivered_at = null,
            a.updated_at = $now
        """,
        {
            "id": event_id,
            "uid": user_id,
            "new_deliver": new_dt.isoformat(),
            "payload": json.dumps(payload, ensure_ascii=False),
            "now": _now_iso(),
        },
    )

    return await get_event(event_id, user_id)


async def respond_to_event(event_id: str, user_id: str, response_value: str) -> dict[str, Any] | None:
    """Record the user's response to an event ('start' | 'snooze_15' | 'skip')."""
    if response_value == "snooze_15":
        return await snooze_event(event_id, user_id, minutes=15)
    if response_value == "skip":
        await cancel_event(event_id, user_id)
        return await get_event(event_id, user_id)
    if response_value == "start":
        await run_write(
            """
            MATCH (a:AgentAction {id: $id, user_id: $uid, type: 'scheduled_event'})
            SET a.status = 'responded',
                a.user_response = 'start',
                a.responded_at = $now,
                a.updated_at = $now
            """,
            {"id": event_id, "uid": user_id, "now": _now_iso()},
        )
        return await get_event(event_id, user_id)
    raise ValueError(f"Unknown response value: {response_value!r}")
