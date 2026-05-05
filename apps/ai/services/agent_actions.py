"""Typed button actions for AgentAction notifications.

When the agent surfaces an `AgentAction` with `requires_response=true`, the
`response_options` JSON array carries one entry per button. Each entry now has
the shape:

    {"value": "...", "label": "...", "action": <ButtonAction>, "payload": {...}}

The `action` field declares what tapping the button should DO in the knowledge
graph (vs. the legacy free-text-only response). When `action` is missing or
null, this module is bypassed and the response falls back to the original
clarification-question flow in `goal_engine.respond_to_action`.

Executors return a `ButtonResult` so the frontend can navigate, refresh data,
or surface a confirmation message.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from core.db import run_query, run_write

logger = logging.getLogger(__name__)


# ─── Taxonomy ────────────────────────────────────────────────────────────────

# Canonical set of action kinds. Adding new kinds: pick a verb_noun slug, add
# an entry to _EXECUTORS below, and document the payload here.
ACTION_KINDS: set[str] = {
    "open_task",         # payload: {task_id}        → frontend deep-link only
    "complete_task",     # payload: {task_id}        → mark task done
    "start_chat",        # payload: {goal_id?, task_id?} → open ChatOverlay w/ context
    "unlock_next_phase", # payload: {plan_id}        → generate next 3 tasks (Phase 2)
    "mark_blocker",      # payload: {goal_id, blocker_text}
    "pause_goal",        # payload: {goal_id}
    "resume_goal",       # payload: {goal_id}
    "defer_goal",        # payload: {goal_id}        → status=vague, revisit later
    "snooze",            # payload: {hours}          → reschedule deliver_at
    "dismiss",           # payload: {}               → mark action dismissed
}


@dataclass
class ButtonResult:
    success: bool
    message: str = ""
    navigate_to: str | None = None  # frontend route to push, e.g. "/brain/tasks/abc"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


# ─── Target route resolution ────────────────────────────────────────────────

# A "deferred" sentinel: AgentActions waiting on content prefetch sit at this
# date until the prefetcher bumps them to the real deliver_at.
WAITING_FOR_CONTENT_DELIVER_AT = "9999-01-01T00:00:00+00:00"


def compute_target_route(action_type: str, payload: dict[str, Any]) -> str | None:
    """Map an AgentAction's intent to the frontend route the user should land on
    when they tap the notification body (not a specific button).

    Order of precedence:
      1. Explicit ``target_route`` in the payload (agent or caller chose it).
      2. Type-derived defaults (scheduled_event → /brain/calendar).
      3. Payload-id-derived defaults (task → /brain/tasks/<id>, etc).
      4. ``None`` so the frontend can fall back to a sensible default.
    """
    if not isinstance(payload, dict):
        return None

    explicit = payload.get("target_route")
    if isinstance(explicit, str) and explicit:
        return explicit

    if action_type == "scheduled_event":
        return "/brain/calendar"

    task_id = payload.get("task_id")
    if task_id:
        return f"/brain/tasks/{task_id}"

    plan_id = payload.get("plan_id")
    if plan_id:
        return f"/brain/plans?id={plan_id}"

    goal_id = payload.get("goal_id")
    if goal_id:
        return f"/brain/goals?id={goal_id}"

    session_id = payload.get("chat_session_id") or payload.get("session_id")
    if session_id:
        return f"/brain/chat?session={session_id}"

    node_id = payload.get("node_id") or payload.get("knowledge_id")
    if node_id:
        return f"/brain?id={node_id}"

    if action_type in ("clarification_question", "nudge", "suggestion"):
        return "/brain/chat?scope=mentor"

    return None


async def _content_ready_for(payload: dict[str, Any]) -> bool:
    """Return True if the content this action depends on is already generated.

    The action declares its dependency via ``payload.requires_content_for`` (a
    task_id). Actions without that key are always considered ready.
    """
    task_id = payload.get("requires_content_for") if isinstance(payload, dict) else None
    if not task_id:
        return True
    try:
        from apps.ai.services.study_content import task_has_content
        return await task_has_content(task_id)
    except Exception:
        # Fail open — don't block delivery on a transient lookup error.
        logger.warning("Content readiness check failed for task %s", task_id, exc_info=True)
        return True


async def release_deferred_for_task(task_id: str) -> int:
    """Bump deliver_at to now for every AgentAction that was waiting on this
    task's content. Called by the prefetcher right after content is saved.

    Returns the number of actions released.
    """
    if not task_id:
        return 0
    rows = await run_query(
        """
        MATCH (a:AgentAction {status: 'pending', deliver_at: $sentinel})
        WHERE a.payload CONTAINS $needle
        RETURN a.id AS id, a.payload AS payload
        """,
        {"sentinel": WAITING_FOR_CONTENT_DELIVER_AT, "needle": task_id},
    )
    released = 0
    now = _now_iso()
    for row in rows:
        try:
            p = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(p, dict) or p.get("requires_content_for") != task_id:
            continue
        await run_write(
            """
            MATCH (a:AgentAction {id: $id})
            SET a.deliver_at = $now, a.updated_at = $now
            """,
            {"id": row["id"], "now": now},
        )
        released += 1
    return released


# ─── Public router ──────────────────────────────────────────────────────────

async def execute_button_action(
    action_id: str,
    user_id: str,
    kind: str,
    payload: dict[str, Any],
) -> ButtonResult:
    """Run one typed button action and mark the AgentAction responded.

    Always marks the AgentAction `responded` even if the executor errors —
    we record the user's intent regardless. Failures surface in `message`.
    """
    if kind not in ACTION_KINDS:
        return ButtonResult(success=False, message=f"Acción desconocida: {kind}")

    executor = _EXECUTORS.get(kind)
    if executor is None:
        return ButtonResult(success=False, message=f"Acción sin handler: {kind}")

    # Verify the action exists and belongs to the user; load current state.
    rows = await run_query(
        """
        MATCH (a:AgentAction {id: $id, user_id: $uid})
        RETURN a.payload AS action_payload, a.status AS status, a.deliver_at AS deliver_at
        """,
        {"id": action_id, "uid": user_id},
    )
    if not rows:
        return ButtonResult(success=False, message="Notificación no encontrada")

    if rows[0].get("status") not in ("pending", "delivering", "delivered"):
        return ButtonResult(success=False, message="Notificación ya respondida")

    try:
        result = await executor(action_id, user_id, payload, rows[0])
    except Exception as exc:
        logger.exception("Button executor %s failed for action %s", kind, action_id)
        await _mark_responded(action_id, kind, payload, error=str(exc))
        return ButtonResult(success=False, message=f"Error ejecutando: {exc}")

    # Snooze handles its own bookkeeping (it leaves status pending).
    if kind != "snooze":
        await _mark_responded(action_id, kind, payload)

    return result


async def _mark_responded(
    action_id: str,
    kind: str,
    payload: dict[str, Any],
    error: str | None = None,
) -> None:
    """Record that the user tapped a button on this action."""
    response_blob = json.dumps({"action": kind, "payload": payload, "error": error})
    await run_write(
        """
        MATCH (a:AgentAction {id: $id})
        SET a.status = 'responded',
            a.user_response = $resp,
            a.responded_at = $now,
            a.updated_at = $now
        """,
        {"id": action_id, "resp": response_blob, "now": _now_iso()},
    )


# ─── Executors ──────────────────────────────────────────────────────────────

async def _exec_open_task(action_id, user_id, payload, action_row):
    task_id = payload.get("task_id")
    if not task_id:
        return ButtonResult(success=False, message="Falta task_id")
    return ButtonResult(
        success=True,
        message="Abriendo tarea",
        navigate_to=f"/brain/tasks/{task_id}",
    )


async def _exec_complete_task(action_id, user_id, payload, action_row):
    task_id = payload.get("task_id")
    if not task_id:
        return ButtonResult(success=False, message="Falta task_id")

    # Load existing properties so we merge instead of overwriting.
    rows = await run_query(
        "MATCH (t:EntityInstance {id: $id, entity_type: 'PlanningTask'}) "
        "RETURN t.properties AS props",
        {"id": task_id},
    )
    if not rows:
        return ButtonResult(success=False, message="Tarea no encontrada")

    raw = rows[0].get("props") or "{}"
    try:
        existing = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (json.JSONDecodeError, TypeError):
        existing = {}

    if existing.get("userId") and existing.get("userId") != user_id:
        return ButtonResult(success=False, message="Tarea de otro usuario")

    now = _now_iso()
    merged = {**existing, "status": "done", "completedAt": now, "updatedAt": now}

    await run_write(
        "MATCH (t:EntityInstance {id: $id}) "
        "SET t.properties = $props, t.updated_at = $now",
        {"id": task_id, "props": json.dumps(merged, ensure_ascii=False), "now": now},
    )

    # Fire the same interaction event the UI fires so the reflection cycle
    # (and Phase 2 next-task generator) picks it up.
    try:
        from apps.ai.services.interactions import record_interaction
        await record_interaction(
            user_id=user_id,
            event_type="task.completed",
            target_id=task_id,
            target_type="PlanningTask",
            source="agent_action_button",
        )
    except Exception:
        logger.warning("Failed to record interaction for task.completed", exc_info=True)

    return ButtonResult(
        success=True,
        message="Tarea marcada como hecha",
        navigate_to=f"/brain/tasks/{task_id}",
    )


async def _exec_start_chat(action_id, user_id, payload, action_row):
    task_id = payload.get("task_id")
    goal_id = payload.get("goal_id")
    qs = []
    if task_id:
        qs.append(f"task={task_id}")
    if goal_id:
        qs.append(f"goal={goal_id}")
    qs.append("scope=mentor")
    return ButtonResult(
        success=True,
        message="Abriendo chat con tu mentor",
        navigate_to="/chat?" + "&".join(qs),
    )


async def _exec_unlock_next_phase(action_id, user_id, payload, action_row):
    plan_id = payload.get("plan_id")
    if not plan_id:
        return ButtonResult(success=False, message="Falta plan_id")
    # Phase 2 wires the real generator. For now we just acknowledge.
    try:
        from apps.ai.services.goal_engine import generate_next_tasks
        n = await generate_next_tasks(plan_id=plan_id, user_id=user_id, n=3)
        return ButtonResult(
            success=True,
            message=f"Generé {n} tareas nuevas",
            navigate_to=f"/plans/{plan_id}",
        )
    except (ImportError, AttributeError):
        # Phase 2 hasn't been merged yet — record intent so it runs when wired.
        return ButtonResult(
            success=True,
            message="Quedó agendado generar las próximas tareas",
            navigate_to=f"/plans/{plan_id}",
        )


async def _exec_mark_blocker(action_id, user_id, payload, action_row):
    goal_id = payload.get("goal_id")
    blocker = payload.get("blocker_text") or ""
    if not goal_id:
        return ButtonResult(success=False, message="Falta goal_id")
    from apps.ai.services.goal_engine import update_goal_field
    await update_goal_field(goal_id, "main_blocker", blocker)
    return ButtonResult(success=True, message="Anoté el bloqueo")


def _exec_set_goal_status(new_status: str):
    """Build an executor that switches GoalNode.status to a fixed value."""
    async def runner(action_id, user_id, payload, action_row):
        goal_id = payload.get("goal_id")
        if not goal_id:
            return ButtonResult(success=False, message="Falta goal_id")
        from apps.ai.services.goal_engine import update_goal_field
        await update_goal_field(goal_id, "status", new_status)
        return ButtonResult(success=True, message=f"Meta marcada como {new_status}")
    return runner


async def _exec_snooze(action_id, user_id, payload, action_row):
    hours = payload.get("hours")
    try:
        hours = int(hours)
    except (TypeError, ValueError):
        hours = 24
    new_when = (datetime.now(UTC) + timedelta(hours=hours)).isoformat()
    await run_write(
        """
        MATCH (a:AgentAction {id: $id})
        SET a.deliver_at = $when,
            a.status = 'pending',
            a.updated_at = $now,
            a.snooze_count = coalesce(a.snooze_count, 0) + 1
        """,
        {"id": action_id, "when": new_when, "now": _now_iso()},
    )
    return ButtonResult(success=True, message=f"Reagendado en {hours}h")


async def _exec_dismiss(action_id, user_id, payload, action_row):
    await run_write(
        """
        MATCH (a:AgentAction {id: $id})
        SET a.status = 'dismissed', a.updated_at = $now
        """,
        {"id": action_id, "now": _now_iso()},
    )
    return ButtonResult(success=True, message="Notificación archivada")


_EXECUTORS = {
    "open_task":          _exec_open_task,
    "complete_task":      _exec_complete_task,
    "start_chat":         _exec_start_chat,
    "unlock_next_phase":  _exec_unlock_next_phase,
    "mark_blocker":       _exec_mark_blocker,
    "snooze":             _exec_snooze,
    "dismiss":            _exec_dismiss,
    "pause_goal":         _exec_set_goal_status("paused"),
    "resume_goal":        _exec_set_goal_status("active"),
    "defer_goal":         _exec_set_goal_status("vague"),
}
