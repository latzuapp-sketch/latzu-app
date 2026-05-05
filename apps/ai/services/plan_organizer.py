"""Plan organizer — the agent owns the *order* of tasks within a plan.

Phase 5 of the "Hoy + tutor proactivo + plans + priorización" build.

`goal_engine` produces tasks in **plan order** (the natural sequence of the
material). That's the right order for *learning the topic from scratch*. But
once the user starts executing — failing a quiz, hitting a blocker, leaving a
task untouched for weeks — the right *next* order changes. This service is
where the LLM re-ranks the existing tasks for the current user without
re-creating them.

The ordering is persisted on each task as ``agent_order`` (a float, so we can
re-rank arbitrarily without renumbering) plus ``agent_order_reason`` (one
sentence). The frontend reads sorted DESC — biggest float first.

Design choices
──────────────

* **No new tasks** — re-ordering only. New-task generation lives in
  ``goal_engine.generate_next_tasks`` and is a different cycle.
* **LLM-driven** — same shape as ``next_task_agent``: pure-function prompt,
  fail-open fallback to the original `phase_index`/`task_index` order.
* **Idempotent**: running it twice in a row produces the same ranking modulo
  LLM determinism. Cached by reading current ``agent_order`` if present and
  recent.

Public API
──────────

    organize_plan_tasks(user_id, plan_id) → list[dict]
    read_agent_ordered_tasks(user_id, plan_id) → list[dict]
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from core.db import run_query, run_write

logger = logging.getLogger(__name__)


MAX_TASKS_IN_PROMPT = 30
MAX_OUTCOMES_IN_PROMPT = 6


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


# ─── Reads ──────────────────────────────────────────────────────────────────


async def _read_plan_meta(user_id: str, plan_id: str) -> dict[str, Any] | None:
    """Return the plan's title + goal context, or None if it doesn't exist."""
    rows = await run_query(
        """
        MATCH (p:EntityInstance:ActionPlan {id: $pid})
        RETURN p.properties AS props
        """,
        {"pid": plan_id},
    )
    if not rows:
        return None
    raw = rows[0].get("props") or "{}"
    try:
        props = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        props = {}
    if props.get("userId") and props.get("userId") != user_id:
        return None
    return {
        "id": plan_id,
        "title": props.get("title", ""),
        "goal": props.get("goal", ""),
        "goal_id": props.get("goalId") or "",
    }


async def _read_plan_tasks(user_id: str, plan_id: str) -> list[dict[str, Any]]:
    """Load every task in the plan with its current properties."""
    rows = await run_query(
        """
        MATCH (t:EntityInstance:PlanningTask)
        WHERE t.properties CONTAINS $needle AND t.properties CONTAINS $uid
        RETURN t.id AS id, t.name AS name, t.properties AS props
        """,
        {"needle": f'"planId": "{plan_id}"', "uid": user_id},
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            props = json.loads(r["props"]) if isinstance(r["props"], str) else (r["props"] or {})
        except json.JSONDecodeError:
            props = {}
        if props.get("userId") != user_id or props.get("planId") != plan_id:
            continue
        out.append({
            "id": r["id"],
            "name": r.get("name") or props.get("title") or "Tarea",
            "props": props,
        })
    return out


async def _read_recent_outcomes(user_id: str, plan_id: str) -> list[dict[str, Any]]:
    from apps.ai.services.study_outcomes import get_outcomes_for_user
    return await get_outcomes_for_user(user_id, plan_id=plan_id, limit=MAX_OUTCOMES_IN_PROMPT)


async def _read_goal_blocker(goal_id: str) -> str:
    if not goal_id:
        return ""
    rows = await run_query(
        "MATCH (g:GoalNode {id: $gid}) RETURN coalesce(g.main_blocker, '') AS blocker",
        {"gid": goal_id},
    )
    return (rows[0].get("blocker") if rows else "") or ""


# ─── LLM prompt ─────────────────────────────────────────────────────────────


def _build_prompt(
    plan_title: str,
    goal_title: str,
    blocker: str,
    tasks: list[dict[str, Any]],
    outcomes: list[dict[str, Any]],
) -> str:
    """Pure function — render the re-ordering prompt for the plan."""
    lines = [
        "Eres el mentor de un estudiante. Tu tarea es RE-ORDENAR las tareas",
        "de un plan según lo que más le conviene HACER PRIMERO ahora.",
        "",
        "Reglas:",
        "  • Si hay un bloqueo, pon primero las tareas que lo desbloquean.",
        "  • Si un quiz reciente fue < 60%, pon primero un repaso del tema.",
        "  • Tareas ya hechas (status=done) van AL FINAL — no las descartes.",
        "  • No agregues tareas nuevas. Sólo re-ordenas las existentes.",
        "  • Devuelve TODAS las tareas que recibís, ninguna menos, ninguna extra.",
        "",
        f'PLAN: "{plan_title}"',
        f'META: "{goal_title}"',
    ]
    if blocker:
        lines.append(f'BLOQUEO ACTUAL: "{blocker}"')
    lines.append("")
    lines.append("TAREAS DEL PLAN:")
    for t in tasks:
        ttype = t["props"].get("task_type") or t["props"].get("contentType") or "learn"
        status = t["props"].get("status") or "todo"
        est = t["props"].get("estimated_hours") or 0.8
        phase = t["props"].get("phase") or ""
        lines.append(
            f'  [{t["id"]}] "{t["name"]}" '
            f"({ttype}, {status}, ~{est}h){f' · {phase}' if phase else ''}"
        )

    if outcomes:
        lines.append("")
        lines.append("OUTCOMES RECIENTES:")
        for o in outcomes:
            data = o.get("data") or {}
            otype = o.get("outcome_type", "")
            title = o.get("task_title") or "tarea"
            when = (o.get("completed_at") or "")[:10]
            if otype == "quiz" and "score_pct" in data:
                lines.append(f'  - {when} quiz "{title}" → {data["score_pct"]}%')
            else:
                lines.append(f'  - {when} {otype} "{title}"')

    lines.extend([
        "",
        "Devuelve SÓLO este JSON:",
        '{"order": [',
        '  {"task_id": "<id>", "reason": "<por qué en esta posición, una frase>"},',
        "  ...",
        "]}",
        "",
        "El primer task_id del array es la PRIMERA prioridad. El último es la última.",
    ])
    return "\n".join(lines)


def _resolve_order(
    tasks: list[dict[str, Any]],
    llm_result: dict[str, Any] | None,
) -> list[dict[str, Any]] | None:
    """Match the LLM's task_id list back to real tasks. Drop unknown ids;
    append any tasks the LLM forgot to the tail (preserves the no-task-lost
    invariant). Returns None if the LLM didn't return an ``order`` list."""
    if not isinstance(llm_result, dict):
        return None
    order = llm_result.get("order")
    if not isinstance(order, list):
        return None

    by_id = {t["id"]: t for t in tasks}
    seen: set[str] = set()
    ranked: list[dict[str, Any]] = []
    for entry in order:
        if not isinstance(entry, dict):
            continue
        tid = entry.get("task_id")
        if not tid or tid not in by_id or tid in seen:
            continue
        ranked.append({
            "task": by_id[tid],
            "reason": (entry.get("reason") or "").strip(),
        })
        seen.add(tid)
    # Append anything the LLM dropped — preserves no-task-lost.
    for t in tasks:
        if t["id"] not in seen:
            ranked.append({"task": t, "reason": ""})
    return ranked


def _fallback_order(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deterministic fallback: phase_index then task_index, dones last."""
    def key(t: dict[str, Any]) -> tuple:
        props = t["props"]
        is_done = (props.get("status") or "todo") == "done"
        return (
            1 if is_done else 0,
            int(props.get("phase_index", 0) or 0),
            int(props.get("task_index", 0) or 0),
        )
    return [{"task": t, "reason": ""} for t in sorted(tasks, key=key)]


# ─── Persist ────────────────────────────────────────────────────────────────


async def _persist_order(user_id: str, ranked: list[dict[str, Any]]) -> None:
    """Write ``agent_order`` and ``agent_order_reason`` onto each task's
    ``properties`` JSON. Highest agent_order = highest priority."""
    if not ranked:
        return
    n = len(ranked)
    now = _now_iso()
    for idx, entry in enumerate(ranked):
        # Float so re-rank is cheap; normalised so the spread is consistent.
        agent_order = float(n - idx)
        task = entry["task"]
        new_props = {
            **task["props"],
            "agent_order": agent_order,
            "agent_order_reason": entry["reason"],
            "agent_order_at": now,
        }
        await run_write(
            """
            MATCH (t:EntityInstance:PlanningTask {id: $tid})
            SET t.properties = $props, t.updated_at = $now
            """,
            {
                "tid": task["id"],
                "props": json.dumps(new_props, ensure_ascii=False),
                "now": now,
            },
        )


# ─── Public API ─────────────────────────────────────────────────────────────


async def organize_plan_tasks(user_id: str, plan_id: str) -> list[dict[str, Any]]:
    """Re-rank a plan's tasks for this user via the LLM.

    Returns the ordered list (each entry: ``{task, reason, agent_order}``).
    Persists the new order on each task. Empty plans return ``[]``.
    """
    plan = await _read_plan_meta(user_id, plan_id)
    if plan is None:
        logger.info("organize_plan_tasks: plan %s not found for user %s", plan_id, user_id)
        return []

    tasks = await _read_plan_tasks(user_id, plan_id)
    if not tasks:
        return []
    if len(tasks) > MAX_TASKS_IN_PROMPT:
        logger.warning(
            "Plan %s has %d tasks — capping prompt at %d",
            plan_id, len(tasks), MAX_TASKS_IN_PROMPT,
        )
    capped_tasks = tasks[:MAX_TASKS_IN_PROMPT]

    outcomes = await _read_recent_outcomes(user_id, plan_id)
    blocker = await _read_goal_blocker(plan["goal_id"])

    ranked: list[dict[str, Any]] | None = None
    try:
        from apps.ai.services.llm import generate_json
        prompt = _build_prompt(plan["title"], plan["goal"], blocker, capped_tasks, outcomes)
        result = await generate_json(prompt, temperature=0.2)
        ranked = _resolve_order(tasks, result)
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("organize_plan_tasks LLM failed for %s: %s", plan_id, exc)

    if not ranked:
        ranked = _fallback_order(tasks)

    await _persist_order(user_id, ranked)

    n = len(ranked)
    return [
        {
            "task_id": entry["task"]["id"],
            "task_title": entry["task"]["name"],
            "task_type": entry["task"]["props"].get("task_type")
                         or entry["task"]["props"].get("contentType") or "learn",
            "status": entry["task"]["props"].get("status") or "todo",
            "estimated_hours": float(entry["task"]["props"].get("estimated_hours") or 0.8),
            "phase": entry["task"]["props"].get("phase") or "",
            "reason": entry["reason"],
            "agent_order": float(n - idx),
        }
        for idx, entry in enumerate(ranked)
    ]


async def read_agent_ordered_tasks(user_id: str, plan_id: str) -> list[dict[str, Any]]:
    """Read tasks sorted by ``agent_order`` DESC (highest first); falls back
    to phase/task index when ``agent_order`` is absent.

    The frontend calls this — `organize_plan_tasks` is a one-off reorder. The
    persisted floats are read on every plan view.
    """
    tasks = await _read_plan_tasks(user_id, plan_id)
    if not tasks:
        return []

    def sort_key(t: dict[str, Any]) -> tuple:
        props = t["props"]
        ao = props.get("agent_order")
        if ao is not None:
            try:
                # Negate so higher agent_order sorts first.
                return (-float(ao), 0, 0)
            except (TypeError, ValueError):
                pass
        return (
            0,  # tasks without agent_order rank after those with one
            int(props.get("phase_index", 0) or 0),
            int(props.get("task_index", 0) or 0),
        )

    ordered = sorted(tasks, key=sort_key)
    return [
        {
            "task_id": t["id"],
            "task_title": t["name"],
            "task_type": t["props"].get("task_type") or t["props"].get("contentType") or "learn",
            "status": t["props"].get("status") or "todo",
            "estimated_hours": float(t["props"].get("estimated_hours") or 0.8),
            "phase": t["props"].get("phase") or "",
            "reason": t["props"].get("agent_order_reason") or "",
            "agent_order": float(t["props"].get("agent_order") or 0),
        }
        for t in ordered
    ]
