"""Next-task priority agent — picks ONE task and books it on the calendar.

Phase 3 of the "Hoy + tutor proactivo + plans + priorización" build.
The Hoy hero card consumes this: instead of showing every pending task across
every goal, it shows exactly the next thing the user should do right now.

Why a separate agent (vs `learning_agent`)
──────────────────────────────────────────
`learning_agent` distributes ALL of a goal's tasks at once, deterministically,
at the user's energy peak. It answers "set me up a weekly schedule".

This agent answers a different question: "given everything happening across
all my goals, what's the SINGLE next thing — and when does it fit in?"
That's a contextual judgement call (last quiz score, current blocker, deadline
pressure, time-since-last-touch) that genuinely benefits from an LLM. So:

  • SELECTION   → LLM, with a tight prompt over the user's current state
  • SCHEDULING  → deterministic, `scheduler.schedule_event` at energy peak

Idempotence: if the picked task already has a non-cancelled calendar block in
the next 24h, we reuse it instead of double-booking.

Public API
──────────

    pick_next_task(user_id, *, schedule=True) → recommendation dict | None
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from core.db import run_query

from apps.ai.services import scheduler

logger = logging.getLogger(__name__)


# ─── Constants ──────────────────────────────────────────────────────────────

# How far ahead we consider an existing calendar block "the same booking" so
# we don't double-schedule a task that's already on the agenda.
EXISTING_BLOCK_LOOKAHEAD_HOURS = 24

# Cap on tokens we send the LLM — five active goals' worth of pending tasks
# plus recent outcomes is enough context.
MAX_GOALS_IN_PROMPT = 5
MAX_TASKS_PER_GOAL = 6
MAX_OUTCOMES_IN_PROMPT = 8


# ─── Helpers ────────────────────────────────────────────────────────────────


def _now() -> datetime:
    return datetime.now(UTC)


def _format_outcome_line(outcome: dict[str, Any]) -> str:
    data = outcome.get("data") or {}
    otype = outcome.get("outcome_type", "")
    title = outcome.get("task_title") or "tarea"
    when = (outcome.get("completed_at") or "")[:10]
    if otype == "quiz":
        pct = data.get("score_pct")
        if pct is not None:
            return f"  - {when} quiz \"{title}\" → {pct}%"
        return f"  - {when} quiz \"{title}\" (sin score)"
    if otype == "flashcard":
        cards = data.get("cards_reviewed", 0)
        return f"  - {when} flashcards \"{title}\" → {cards} cartas"
    if otype == "lesson" or otype == "reading":
        return f"  - {when} lección \"{title}\" completada"
    return f"  - {when} {otype} \"{title}\""


async def _read_state(user_id: str) -> dict[str, Any]:
    """Gather every input the LLM needs in one place. Returns a state dict."""
    from apps.ai.services.goal_engine import get_user_goals
    from apps.ai.services.learning_agent import _read_plan_tasks, _read_user_energy_hour
    from apps.ai.services.study_outcomes import get_outcomes_for_user

    goals = await get_user_goals(user_id)
    active_goals = [
        g for g in goals
        if g.get("status") in {"active", "clear"} and g.get("plan_id")
    ][:MAX_GOALS_IN_PROMPT]

    goals_with_tasks: list[dict[str, Any]] = []
    for goal in active_goals:
        plan_id = goal["plan_id"]
        tasks = await _read_plan_tasks(user_id, plan_id)
        # Only pending tasks — done tasks aren't candidates.
        pending = [t for t in tasks if (t["props"].get("status") or "todo") != "done"]
        if not pending:
            continue
        goals_with_tasks.append({
            "goal": goal,
            "plan_id": plan_id,
            "pending_tasks": pending[:MAX_TASKS_PER_GOAL],
        })

    energy_hour = await _read_user_energy_hour(user_id)
    outcomes = await get_outcomes_for_user(user_id, limit=MAX_OUTCOMES_IN_PROMPT)
    upcoming = await scheduler.list_upcoming(user_id, days_ahead=1, limit=20)

    return {
        "goals_with_tasks": goals_with_tasks,
        "energy_hour": energy_hour,
        "outcomes": outcomes,
        "upcoming_blocks": upcoming,
    }


def _build_prompt(state: dict[str, Any]) -> str:
    """Render the LLM prompt from a state dict. Pure function — no I/O."""
    lines: list[str] = [
        "Eres el mentor de un estudiante. Tu tarea AHORA es elegir UNA SOLA",
        "próxima tarea concreta — la que más le conviene hacer en su próxima",
        "sesión, no las tres siguientes. Sé directo y razona como un mentor:",
        "atiende bloqueos primero, refuerza temas con bajo desempeño, no avances",
        "si hay un quiz reciente con < 60%.",
        "",
        "ESTADO ACTUAL:",
    ]

    for entry in state["goals_with_tasks"]:
        goal = entry["goal"]
        lines.append("")
        deadline = goal.get("deadline") or "—"
        progress = round(float(goal.get("progress_score") or 0) * 100)
        blocker = goal.get("main_blocker") or "—"
        lines.append(
            f'· Meta "{goal.get("title", "")}" '
            f"(deadline {deadline}, progreso {progress}%, bloqueo: {blocker})"
        )
        lines.append("  Tareas pendientes (en orden del plan):")
        for t in entry["pending_tasks"]:
            ttype = t["props"].get("task_type") or t["props"].get("contentType") or "learn"
            est = t["props"].get("estimated_hours") or 0.8
            phase = t["props"].get("phase") or ""
            lines.append(
                f'    [{t["id"]}] "{t["name"]}" ({ttype}, ~{est}h){f" · {phase}" if phase else ""}'
            )

    if state["outcomes"]:
        lines.append("")
        lines.append("OUTCOMES RECIENTES:")
        for o in state["outcomes"]:
            lines.append(_format_outcome_line(o))

    if state["upcoming_blocks"]:
        lines.append("")
        lines.append("AGENDA YA RESERVADA (próximas 24h):")
        for b in state["upcoming_blocks"]:
            when = b.get("scheduled_at") or ""
            kind = b.get("kind") or ""
            title = (b.get("title") or "").strip()
            lines.append(f"  - {when} {kind} \"{title[:40]}\"")

    lines.extend([
        "",
        "Devuelve SÓLO este JSON, sin texto extra:",
        '{"task_id": "<id exactamente como aparece arriba>",',
        ' "reason": "<por qué esta tarea ahora, en una frase, en español>"}',
    ])
    return "\n".join(lines)


def _fallback_pick(state: dict[str, Any]) -> dict[str, Any] | None:
    """Deterministic fallback when the LLM is unavailable: first pending task
    of the goal with the soonest deadline (or first goal if no deadlines)."""
    if not state["goals_with_tasks"]:
        return None

    def goal_sort_key(entry: dict[str, Any]) -> str:
        return entry["goal"].get("deadline") or "9999"

    sorted_goals = sorted(state["goals_with_tasks"], key=goal_sort_key)
    pick_goal = sorted_goals[0]
    pick_task = pick_goal["pending_tasks"][0]
    return {
        "task": pick_task,
        "goal": pick_goal["goal"],
        "plan_id": pick_goal["plan_id"],
        "reason": "Es la siguiente tarea pendiente del plan con el deadline más cercano.",
        "fallback": True,
    }


def _resolve_pick(
    state: dict[str, Any], llm_result: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Match the LLM's chosen task_id back to the in-prompt candidate."""
    if not isinstance(llm_result, dict):
        return None
    task_id = llm_result.get("task_id")
    reason = (llm_result.get("reason") or "").strip()
    if not task_id:
        return None
    for entry in state["goals_with_tasks"]:
        for t in entry["pending_tasks"]:
            if t["id"] == task_id:
                return {
                    "task": t,
                    "goal": entry["goal"],
                    "plan_id": entry["plan_id"],
                    "reason": reason or "Siguiente tarea recomendada por el mentor.",
                    "fallback": False,
                }
    return None


# ─── Calendar slotting ──────────────────────────────────────────────────────


async def _existing_block_for_task(
    user_id: str, task_id: str, *, lookahead_hours: int
) -> dict[str, Any] | None:
    """Return the soonest pending calendar block already booked for this task
    in the next ``lookahead_hours``, or None.

    Queries Neo4j directly because :func:`scheduler.list_upcoming` projects a
    fixed set of keys and doesn't surface ``payload.task_id``.
    """
    now = _now()
    cutoff = (now + timedelta(hours=lookahead_hours)).isoformat()
    rows = await run_query(
        """
        MATCH (a:AgentAction {user_id: $uid, type: 'scheduled_event'})
        WHERE a.status IN ['pending', 'delivered']
          AND a.deliver_at >= $now
          AND a.deliver_at <= $cutoff
          AND a.payload CONTAINS $needle
        RETURN a.id AS id,
               a.deliver_at AS scheduled_at,
               a.payload AS payload,
               a.status AS status
        ORDER BY a.deliver_at ASC
        LIMIT 1
        """,
        {"uid": user_id, "now": now.isoformat(), "cutoff": cutoff, "needle": task_id},
    )
    if not rows:
        return None
    row = rows[0]
    try:
        payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else (row["payload"] or {})
    except json.JSONDecodeError:
        payload = {}
    # ``CONTAINS`` is a substring match on the JSON text — confirm the task_id
    # really lives in the payload key we expect, not in some unrelated field.
    if payload.get("task_id") != task_id:
        return None
    return {
        "id": row["id"],
        "scheduled_at": row["scheduled_at"],
        "duration_minutes": payload.get("duration_minutes"),
        "status": row.get("status"),
    }


def _next_slot_at_energy_peak(
    energy_hour: int,
    booked_iso_starts: list[str],
    duration_minutes: int,
    *,
    now: Optional[datetime] = None,
) -> datetime:
    """Pick the next free hour slot at or after `energy_hour` today, advancing
    by 1h if there's a conflict, jumping to tomorrow's energy_hour after 22:00.
    """
    now = now or _now()
    candidate = now.replace(hour=energy_hour, minute=0, second=0, microsecond=0)
    if candidate <= now + timedelta(minutes=5):
        # Past the peak today (or right at it) — defer to tomorrow's peak.
        candidate = (now + timedelta(days=1)).replace(
            hour=energy_hour, minute=0, second=0, microsecond=0
        )

    booked_set = {iso[:16] for iso in booked_iso_starts if iso}  # minute-precision
    while True:
        key = candidate.isoformat()[:16]
        if key not in booked_set:
            return candidate
        # Bump 1h. After 22:00 jump to next day's energy_hour.
        if candidate.hour >= 22:
            candidate = (candidate + timedelta(days=1)).replace(
                hour=energy_hour, minute=0, second=0, microsecond=0
            )
        else:
            candidate = candidate + timedelta(hours=1)


# ─── Public entry point ────────────────────────────────────────────────────


async def pick_next_task(
    user_id: str,
    *,
    schedule: bool = True,
) -> dict[str, Any] | None:
    """Choose ONE next task and (optionally) book it on the calendar.

    Returns ``None`` when there are no active goals with pending tasks. The
    caller (UI / Hoy hero card) renders an empty state in that case.
    """
    if not user_id:
        return None

    state = await _read_state(user_id)
    if not state["goals_with_tasks"]:
        logger.info("pick_next_task: user %s has no actionable pending tasks", user_id)
        return None

    # ── 1) LLM picks ──────────────────────────────────────────────────────
    pick: dict[str, Any] | None = None
    try:
        from apps.ai.services.llm import generate_json
        prompt = _build_prompt(state)
        llm_result = await generate_json(prompt, temperature=0.2)
        pick = _resolve_pick(state, llm_result)
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("pick_next_task LLM failed for user %s: %s", user_id, exc)

    if pick is None:
        pick = _fallback_pick(state)
    if pick is None:
        return None

    task = pick["task"]
    goal = pick["goal"]
    plan_id = pick["plan_id"]

    # ── 2) Reuse existing calendar block if any ──────────────────────────
    existing = await _existing_block_for_task(
        user_id, task["id"], lookahead_hours=EXISTING_BLOCK_LOOKAHEAD_HOURS
    )
    scheduled_event_id: str | None = None
    scheduled_at: str | None = None
    duration_minutes: int

    from apps.ai.services.learning_agent import _block_minutes, _kind_for_task
    kind = _kind_for_task(task["props"], task_index=0)
    duration_minutes = _block_minutes(task["props"].get("estimated_hours"), kind)

    if existing:
        scheduled_event_id = existing["id"]
        scheduled_at = existing.get("scheduled_at")
        duration_minutes = int(existing.get("duration_minutes") or duration_minutes)
    elif schedule:
        # ── 3) Book a new block at next free energy-peak slot ─────────────
        booked_starts = [b.get("scheduled_at", "") for b in state["upcoming_blocks"]]
        slot = _next_slot_at_energy_peak(
            energy_hour=state["energy_hour"],
            booked_iso_starts=booked_starts,
            duration_minutes=duration_minutes,
        )
        try:
            event = await scheduler.schedule_event(
                user_id=user_id,
                kind=kind,
                title=task["name"][:200],
                description=(task["props"].get("description") or "")[:1000],
                when_iso=slot.isoformat(),
                duration_minutes=duration_minutes,
                related_target_id=plan_id,
                created_by="next_task_agent",
                metadata={
                    "task_id": task["id"],
                    "plan_id": plan_id,
                    "goal_id": goal.get("id"),
                    "from": "next_task_agent",
                },
            )
            scheduled_event_id = event["id"]
            scheduled_at = event["scheduled_at"]
        except Exception as exc:
            logger.warning(
                "pick_next_task: schedule_event failed for task %s: %s",
                task["id"], exc,
            )

    return {
        "task_id": task["id"],
        "task_title": task["name"],
        "task_type": task["props"].get("task_type") or task["props"].get("contentType") or "learn",
        "estimated_minutes": duration_minutes,
        "plan_id": plan_id,
        "plan_title": (goal.get("title") or "") + " — plan",
        "goal_id": goal.get("id"),
        "goal_title": goal.get("title", ""),
        "reason": pick["reason"],
        "scheduled_event_id": scheduled_event_id,
        "scheduled_at": scheduled_at,
        "duration_minutes": duration_minutes,
        "fallback_used": pick.get("fallback", False),
    }
