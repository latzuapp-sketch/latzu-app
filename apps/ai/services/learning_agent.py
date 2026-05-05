"""Learning Agent — turns a clear goal + plan into a fully timeboxed agenda.

The goal_engine produces an `ActionPlan` (with phases) and `PlanningTask`
nodes. By itself this is a list — the user still has to decide *when* to
do things. This agent takes the next layer: given availability
(hours/week, deadline) it deterministically distributes the existing tasks
across calendar blocks, picks a kind per block (study / focus / review /
reading / quiz / check_in), and persists each block via `scheduler.py`.

It does NOT call the LLM. It's intentionally deterministic so:
  • the user can re-run it freely (e.g. after they update availability)
  • tests can assert exact placement
  • errors surface immediately rather than getting buried in prompt drift

When the LLM-driven nuance is needed (adapting after a poor outcome,
deciding to bump difficulty), that lives in `goal_engine.generate_next_tasks`
and surfaces here on the next regeneration.

Public API
──────────
  • `generate_learning_schedule(user_id, goal_id, hours_per_week, deadline_iso=None,
                                start_iso=None, replace_existing=True)` →
        list of created `ScheduledEvent` dicts.

  • `clear_existing_schedule(user_id, goal_id)` →
        cancels every pending future event whose `related_target_id` is the goal's
        plan_id. Idempotent.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, time, timedelta
from typing import Any, Iterable

from core.db import run_query, run_write
from apps.ai.services import scheduler

logger = logging.getLogger(__name__)


# ─── Constants ───────────────────────────────────────────────────────────────

# Map a goal_engine task_type → ScheduledEvent kind. Missing keys fall back
# to 'study_session' which is the most generic block.
TASK_TYPE_TO_KIND: dict[str, str] = {
    "learn": "study_session",
    "practice": "focus_block",
    "review": "review_session",
    "build": "focus_block",
    "read": "study_session",
    "quiz": "study_session",
}

# Default block sizes (minutes) per kind. The actual size for a task is
# `min(MAX_BLOCK_MIN, max(MIN_BLOCK_MIN, estimated_hours * 60))` — but we
# clamp to these defaults when no estimate is available.
DEFAULT_BLOCK_MIN: dict[str, int] = {
    "study_session": 50,
    "focus_block": 90,
    "review_session": 25,
    "reminder": 15,
    "check_in": 10,
}
MIN_BLOCK_MIN = 25
MAX_BLOCK_MIN = 120

# A check-in is queued every Nth task (mentor verification cadence).
CHECK_IN_EVERY_N_TASKS = 5
CHECK_IN_DURATION_MIN = 10

# Hours mapped from `User.energy_peak`. Same table goal_engine uses for the
# kickoff; kept duplicated rather than imported because goal_engine imports
# from us indirectly and we want zero risk of an import cycle.
ENERGY_PEAK_HOUR: dict[str, int] = {
    "morning": 7,
    "midday": 12,
    "afternoon": 16,
    "evening": 19,
    "night": 21,
}

# How many distinct sessions per week to spread the work across, given a
# weekly total. Matches a Mon/Wed/Fri or Tue/Thu cadence intuition.
def _sessions_per_week(hours_per_week: float) -> int:
    if hours_per_week <= 2:
        return 2
    if hours_per_week <= 5:
        return 3
    if hours_per_week <= 8:
        return 4
    return 5


# Day-of-week ordering for spreading sessions: Mon, Wed, Fri, Tue, Thu, Sat, Sun.
# We never schedule Sunday for a 5-day cadence; Sunday only enters at 6+.
SESSION_WEEKDAYS_ORDER = [0, 2, 4, 1, 3, 5, 6]  # python weekday(): 0=Mon


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _parse_iso(value: str) -> datetime:
    cleaned = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _block_minutes(estimated_hours: float | int | None, kind: str) -> int:
    default = DEFAULT_BLOCK_MIN.get(kind, 50)
    if estimated_hours is None:
        return default
    try:
        mins = int(round(float(estimated_hours) * 60))
    except (TypeError, ValueError):
        return default
    return max(MIN_BLOCK_MIN, min(MAX_BLOCK_MIN, mins))


def _kind_for_task(task_props: dict[str, Any], task_index: int) -> str:
    """Pick a calendar kind for a task based on its declared type."""
    raw = (task_props.get("task_type") or task_props.get("contentType") or "").lower()
    if raw in TASK_TYPE_TO_KIND:
        return TASK_TYPE_TO_KIND[raw]
    if raw == "quiz":
        return "study_session"
    return "study_session"


def _pick_session_weekdays(sessions: int) -> set[int]:
    """Return a set of python `weekday()` ints to use as the weekly cadence."""
    return set(SESSION_WEEKDAYS_ORDER[: max(1, min(7, sessions))])


def _next_session_slot(
    cursor: datetime,
    weekdays: set[int],
    energy_hour: int,
) -> datetime:
    """Advance `cursor` to the next datetime matching one of `weekdays` at energy_hour.

    Always lands strictly after `cursor`. Time component is normalised to
    energy_hour:00 in the cursor's tz.
    """
    candidate = cursor.replace(hour=energy_hour, minute=0, second=0, microsecond=0)
    if candidate <= cursor:
        candidate = candidate + timedelta(days=1)
    # Walk forward at most 7 days until we hit an allowed weekday
    for _ in range(7):
        if candidate.weekday() in weekdays:
            return candidate
        candidate = candidate + timedelta(days=1)
    return candidate  # should never happen — at least one weekday is in set


# ─── Plan reads ──────────────────────────────────────────────────────────────


async def _read_plan_tasks(user_id: str, plan_id: str) -> list[dict[str, Any]]:
    """Return tasks for a plan, ordered by phase_index then task_index."""
    import json as _json
    rows = await run_query(
        """
        MATCH (t:EntityInstance {entity_type: 'PlanningTask', user_id: $uid})
        WHERE t.properties CONTAINS $needle
        RETURN t.id AS id, t.name AS name, t.properties AS props
        """,
        {"uid": user_id, "needle": f'"planId": "{plan_id}"'},
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            props = _json.loads(r["props"]) if isinstance(r["props"], str) else (r["props"] or {})
        except _json.JSONDecodeError:
            props = {}
        out.append(
            {
                "id": r["id"],
                "name": r.get("name") or props.get("title") or "Tarea",
                "props": props,
            }
        )
    out.sort(
        key=lambda t: (
            int(t["props"].get("phase_index", 0) or 0),
            int(t["props"].get("task_index", 0) or 0),
        )
    )
    return out


async def _read_user_energy_hour(user_id: str) -> int:
    rows = await run_query(
        "MATCH (u:User {id: $uid}) RETURN coalesce(u.energy_peak, 'evening') AS peak",
        {"uid": user_id},
    )
    peak = (rows[0].get("peak") if rows else "evening") or "evening"
    return ENERGY_PEAK_HOUR.get(peak, 19)


# ─── Cancel previous schedule ───────────────────────────────────────────────


async def clear_existing_schedule(user_id: str, plan_id: str) -> int:
    """Cancel all pending future events whose related_target_id == plan_id.

    Returns the number of cancelled events.
    """
    now_iso = datetime.now(UTC).isoformat()
    rows = await run_query(
        """
        MATCH (a:AgentAction {user_id: $uid, type: 'scheduled_event'})
        WHERE a.status = 'pending' AND a.deliver_at >= $now
        RETURN a.id AS id, a.payload AS payload
        """,
        {"uid": user_id, "now": now_iso},
    )
    import json as _json
    cancelled = 0
    for r in rows:
        try:
            payload = _json.loads(r["payload"]) if isinstance(r["payload"], str) else (r["payload"] or {})
        except _json.JSONDecodeError:
            payload = {}
        if payload.get("related_target_id") != plan_id:
            continue
        ok = await scheduler.cancel_event(r["id"], user_id)
        if ok:
            cancelled += 1
    return cancelled


# ─── Public entrypoint ──────────────────────────────────────────────────────


async def generate_learning_schedule(
    user_id: str,
    goal_id: str,
    *,
    hours_per_week: float | None = None,
    deadline_iso: str | None = None,
    start_iso: str | None = None,
    replace_existing: bool = True,
) -> dict[str, Any]:
    """Generate a full timeboxed agenda for a goal.

    Reads the goal's plan + tasks, distributes them across the weeks until
    deadline at the user's energy-peak hour, and creates a `ScheduledEvent`
    for each task plus a `check_in` every N tasks.

    Returns:
        {
          "goal_id": ...,
          "plan_id": ...,
          "blocks_created": int,
          "first_block_at": str | None,
          "last_block_at": str | None,
          "check_ins_created": int,
          "cancelled_previous": int,
          "events": [ScheduledEvent...],  # newest first
        }
    """
    from apps.ai.services.goal_engine import get_goal

    goal = await get_goal(goal_id, user_id)
    if not goal:
        raise ValueError(f"Goal {goal_id!r} not found for user {user_id!r}")

    plan_id = goal.get("plan_id")
    if not plan_id:
        raise ValueError(
            f"Goal {goal_id!r} has no plan yet. Run the goal_engine clarification "
            f"cycle until status='active' first."
        )

    # Defaults pulled from the goal record itself
    if hours_per_week is None:
        hours_per_week = float(goal.get("time_per_week") or 4.0)
    if deadline_iso is None and goal.get("deadline") and goal["deadline"] != "sin_fecha":
        deadline_iso = goal["deadline"]

    # Source tasks
    tasks = await _read_plan_tasks(user_id, plan_id)
    if not tasks:
        return {
            "goal_id": goal_id, "plan_id": plan_id,
            "blocks_created": 0, "first_block_at": None, "last_block_at": None,
            "check_ins_created": 0, "cancelled_previous": 0, "events": [],
        }

    # Optionally clear previous events tied to this plan
    cancelled_previous = 0
    if replace_existing:
        cancelled_previous = await clear_existing_schedule(user_id, plan_id)

    # Cadence + cursor
    sessions = _sessions_per_week(hours_per_week)
    weekdays = _pick_session_weekdays(sessions)
    energy_hour = await _read_user_energy_hour(user_id)

    if start_iso:
        cursor = _parse_iso(start_iso)
    else:
        cursor = datetime.now(UTC) + timedelta(hours=2)  # don't slot in the next 2h

    deadline_dt = _parse_iso(deadline_iso) if deadline_iso else None

    created: list[dict[str, Any]] = []
    check_ins = 0
    blocks = 0
    goal_title = goal["title"]

    for idx, task in enumerate(tasks):
        slot = _next_session_slot(cursor, weekdays, energy_hour)
        if deadline_dt and slot > deadline_dt:
            logger.info(
                "Stopping schedule for goal %s — slot %s past deadline %s "
                "(%d/%d tasks placed)",
                goal_id, slot.isoformat(), deadline_dt.isoformat(), idx, len(tasks),
            )
            break

        kind = _kind_for_task(task["props"], idx)
        duration = _block_minutes(task["props"].get("estimated_hours"), kind)

        title = task["name"][:200]
        description = (task["props"].get("description") or "").strip()
        # Anchor the description with the goal so the user always sees the link
        description = (
            f"{description}\n\n— Plan: {goal_title}".strip()
        )[:1000]

        ev = await scheduler.schedule_event(
            user_id=user_id,
            kind=kind,
            title=title,
            when_iso=slot.isoformat(),
            description=description,
            duration_minutes=duration,
            related_target_id=plan_id,
            created_by="learning_agent",
            metadata={"task_id": task["id"], "plan_id": plan_id, "goal_id": goal_id},
        )
        created.append(ev)
        blocks += 1
        cursor = slot + timedelta(minutes=duration + 5)  # tiny buffer

        # Check-in cadence
        if (idx + 1) % CHECK_IN_EVERY_N_TASKS == 0:
            ci_slot = cursor + timedelta(days=1)
            ci_slot = _next_session_slot(ci_slot - timedelta(days=1), weekdays, energy_hour)
            if deadline_dt and ci_slot > deadline_dt:
                continue
            ev_ci = await scheduler.schedule_event(
                user_id=user_id,
                kind="check_in",
                title=f"¿Cómo va {goal_title}?",
                when_iso=ci_slot.isoformat(),
                description="Pausa para revisar progreso y ajustar el plan si hace falta.",
                duration_minutes=CHECK_IN_DURATION_MIN,
                related_target_id=plan_id,
                created_by="learning_agent",
                metadata={"plan_id": plan_id, "goal_id": goal_id},
            )
            created.append(ev_ci)
            check_ins += 1
            cursor = ci_slot + timedelta(minutes=CHECK_IN_DURATION_MIN + 5)

    first = created[0]["scheduled_at"] if created else None
    last = created[-1]["scheduled_at"] if created else None

    logger.info(
        "Learning schedule for goal %s: %d blocks (%d check-ins) between %s and %s",
        goal_id, blocks, check_ins, first, last,
    )
    return {
        "goal_id": goal_id,
        "plan_id": plan_id,
        "blocks_created": blocks,
        "first_block_at": first,
        "last_block_at": last,
        "check_ins_created": check_ins,
        "cancelled_previous": cancelled_previous,
        "events": list(reversed(created)),
    }


# ─── Content-on-the-go prefetch ─────────────────────────────────────────────
#
# Runs as part of the cron tick. For every scheduled event whose deliver_at
# is within `lookahead_minutes` and that points at a PlanningTask, we eagerly
# call `study_content.generate_content_for_task` so the user lands on the
# block with quiz / lesson / flashcards already prepared.
#
# Idempotent: `generate_content_for_task` short-circuits when content already
# exists for that task. Safe to invoke every minute.

PREFETCH_KINDS = {"study_session", "review_session", "focus_block"}
PREFETCH_LOOKAHEAD_MIN = 30


async def prefetch_upcoming_content(
    *,
    lookahead_minutes: int = PREFETCH_LOOKAHEAD_MIN,
    limit: int = 50,
) -> dict[str, Any]:
    """Generate content for tasks whose calendar block is starting soon.

    Returns a summary with `prefetched`, `skipped`, `errors` counts and a
    per-task report.
    """
    import json as _json
    from apps.ai.services import study_content

    now = datetime.now(UTC)
    horizon = now + timedelta(minutes=lookahead_minutes)

    rows = await run_query(
        """
        MATCH (a:AgentAction {type: 'scheduled_event'})
        WHERE a.status = 'pending'
          AND a.deliver_at >= $now
          AND a.deliver_at <= $horizon
        RETURN a.id AS id, a.user_id AS user_id, a.payload AS payload
        ORDER BY a.deliver_at ASC
        LIMIT $limit
        """,
        {"now": now.isoformat(), "horizon": horizon.isoformat(), "limit": limit},
    )

    prefetched = 0
    skipped = 0
    errors = 0
    released = 0
    report: list[dict[str, Any]] = []

    from apps.ai.services.agent_actions import release_deferred_for_task

    for r in rows:
        try:
            payload = _json.loads(r["payload"]) if isinstance(r["payload"], str) else (r["payload"] or {})
        except _json.JSONDecodeError:
            payload = {}
        if payload.get("kind") not in PREFETCH_KINDS:
            skipped += 1
            continue
        task_id = payload.get("task_id")
        if not task_id:
            skipped += 1
            continue
        try:
            result = await study_content.generate_content_for_task(
                task_id=task_id,
                user_id=r["user_id"],
                force_regenerate=False,
            )
            if result.get("cached"):
                skipped += 1
                report.append({"task_id": task_id, "status": "cached"})
                # Cached means content is already there — release any
                # AgentActions that were waiting on it (e.g. from a previous
                # tick where the action was created before content existed).
                released += await release_deferred_for_task(task_id)
            elif result.get("error"):
                errors += 1
                report.append({"task_id": task_id, "status": "error", "error": result["error"]})
            else:
                prefetched += 1
                report.append({"task_id": task_id, "status": "generated",
                               "content_type": result.get("content_type")})
                released += await release_deferred_for_task(task_id)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Prefetch failed for task %s: %s", task_id, exc)
            errors += 1
            report.append({"task_id": task_id, "status": "error", "error": str(exc)})

    logger.info(
        "Prefetch tick: %d generated, %d skipped, %d errors, %d released (lookahead %dmin)",
        prefetched, skipped, errors, released, lookahead_minutes,
    )
    return {
        "prefetched": prefetched,
        "skipped": skipped,
        "errors": errors,
        "released": released,
        "report": report,
    }
