"""Goal Achievement Engine — the north star of the Latzu multi-agent system.

Every agent exists to serve one objective: help the user achieve their goals.

Architecture:
  GoalNode  — a first-class Neo4j node with lifecycle: vague → clarifying → clear → active → achieved
  Clarification cycle  — agent picks the most useful next question from the goal's
                         remaining gaps, asks via inline AgentAction
  Plan generation  — when a goal is fully clarified, auto-generate a realistic ActionPlan
  Effectiveness tracking  — observe if AgentActions led to action, calibrate future behavior

Goal "gaps" are the fields the agent still needs to know to write a real plan:
  why, success_criteria, deadline, time_per_week, current_level, main_blocker.
The agent decides each cycle which gap is most useful to ask about next, and
crafts a personal question + 4-5 contextual response options. No fixed sequence.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from core.db import run_query, run_write
from apps.ai.services.llm import generate_json, get_agent_model

logger = logging.getLogger(__name__)

# ── Gap definitions ───────────────────────────────────────────────────────────

# The fields the goal needs filled to produce a realistic plan, in roughly
# preferred order. The agent doesn't have to follow this order — it picks
# whichever gap is most useful to ask about next.
_GAP_FIELDS = [
    "why",
    "success_criteria",
    "deadline",
    "time_per_week",
    "current_level",
    "main_blocker",
]

_GAP_DESCRIPTIONS = {
    "why":              "para qué quieres lograr esto (motivación profunda)",
    "success_criteria": "cómo sabrás exactamente que lo lograste",
    "deadline":         "para cuándo quieres lograrlo",
    "time_per_week":    "cuántas horas/semana puedes dedicarle de forma realista",
    "current_level":    "tu nivel actual con el tema",
    "main_blocker":     "qué te ha frenado antes en intentos similares",
}


def _compute_gaps(goal: dict[str, Any]) -> list[str]:
    """Return the list of fields still empty on the goal, in preferred order."""
    gaps: list[str] = []
    for field in _GAP_FIELDS:
        value = goal.get(field)
        if field == "time_per_week":
            if not value or float(value or 0) <= 0:
                gaps.append(field)
        elif not value or str(value).strip() == "":
            gaps.append(field)
    return gaps


# ── Question generation prompt ───────────────────────────────────────────────

_NEXT_QUESTION_SYSTEM = """\
You are Latzu's goal coach. The user has a goal and you need a few more facts
to write them a realistic plan.

Pick the SINGLE most useful gap to ask about next given what you already know.
Craft ONE personal question (max 200 chars, in Spanish, warm but direct) and
4-5 response options the user can tap.

Option `value` strings should be machine-parseable hints:
- For deadline:        "30_days", "90_days", "180_days", "365_days", "open_ended"
- For time_per_week:   plain numbers like "1.5", "4", "8", "12"
- For why / success_criteria / current_level / main_blocker: short slugs like
  "career_growth", "personal_project", "intermediate", "lack_of_time"

Return ONLY JSON:
{
  "field": "<one of the gap fields you were given>",
  "question": "<personal question>",
  "options": [
    {"value": "<machine-readable>", "label": "<human-readable, max 60 chars>"}
  ]
}
"""

# ── System prompts ────────────────────────────────────────────────────────────

_PLAN_GEN_SYSTEM = """\
You are a goal achievement expert and study planner for Latzu.

A user just clarified their goal completely. Generate a realistic, actionable plan.

Rules:
- Be honest. If the timeline is impossible given available hours, say so and suggest adjustment.
- Create specific, concrete tasks — not vague ones like "study React". Use "Complete React docs: Hooks section (est. 2h)".
- Group tasks into phases (max 4 phases). Each phase has a clear milestone.
- Estimate hours per task realistically. Use the user's current level to calibrate.
- Sequence tasks logically — prerequisites first.
- Total hours must fit within (time_per_week × weeks_available) × 0.8 (20% buffer for life).

Return ONLY valid JSON:
{
  "feasible": true|false,
  "feasibility_note": "one sentence if not feasible — what needs to change",
  "plan_title": "string",
  "plan_description": "string (2 sentences max)",
  "total_hours_estimated": number,
  "phases": [
    {
      "title": "string",
      "milestone": "what the user can do/has when this phase is done",
      "duration_weeks": number,
      "tasks": [
        {
          "title": "string (specific and concrete)",
          "description": "string",
          "estimated_hours": number,
          "priority": "high"|"medium"|"low",
          "type": "learn"|"practice"|"project"|"review"
        }
      ]
    }
  ]
}
"""

_GOAL_DETECT_SYSTEM = """\
You are analyzing a user's activity to detect implicit goals they have not yet stated explicitly.

Look for patterns that suggest clear intentions:
- Topics they return to repeatedly
- Things they say they "want to" or "need to" in chat
- Tasks they create around a common theme
- Books they engage with around a subject

Return ONLY valid JSON:
{
  "detected_goals": [
    {
      "title": "string — concise goal label (max 8 words)",
      "raw_statement": "string — what evidence made you infer this goal",
      "confidence": "high"|"medium"|"low",
      "source": "chat"|"tasks"|"notes"|"books"
    }
  ]
}
Only return goals with confidence medium or higher. Max 3.
If nothing clear, return {"detected_goals": []}.
"""


# ── GoalNode CRUD ─────────────────────────────────────────────────────────────

async def create_goal(
    user_id: str,
    title: str,
    raw_statement: str = "",
    source: str = "manual",
) -> dict[str, Any]:
    """Create a new vague GoalNode. Clarification cycle will begin next reflection."""
    now = datetime.now(UTC).isoformat()
    goal_id = str(uuid.uuid4())
    await run_write(
        """
        CREATE (g:GoalNode {
          id: $id, user_id: $uid,
          title: $title, raw_statement: $raw,
          status: 'vague',
          why: '', success_criteria: '', deadline: '',
          time_per_week: 0.0, current_level: '', main_blocker: '',
          progress_score: 0.0, plan_id: '',
          pending_question_signal_id: '',
          source: $source,
          last_activity: $now,
          created_at: $now, updated_at: $now
        })
        """,
        {"id": goal_id, "uid": user_id, "title": title,
         "raw": raw_statement or title, "source": source, "now": now},
    )
    return await get_goal(goal_id, user_id) or {}


async def get_goal(goal_id: str, user_id: str) -> dict[str, Any] | None:
    rows = await run_query(
        "MATCH (g:GoalNode {id: $id, user_id: $uid}) RETURN g",
        {"id": goal_id, "uid": user_id},
    )
    return _row_to_goal(rows[0]["g"]) if rows else None


async def get_user_goals(
    user_id: str,
    status: str | None = None,
) -> list[dict[str, Any]]:
    where = "WHERE g.user_id = $uid"
    if status:
        where += " AND g.status = $status"
    rows = await run_query(
        f"MATCH (g:GoalNode) {where} RETURN g ORDER BY g.created_at DESC",
        {"uid": user_id, "status": status or ""},
    )
    return [_row_to_goal(r["g"]) for r in rows]


async def update_goal_field(goal_id: str, field: str, value: str) -> None:
    now = datetime.now(UTC).isoformat()
    allowed = {"why", "success_criteria", "deadline", "time_per_week",
               "current_level", "main_blocker", "status", "plan_id",
               "progress_score", "pending_question_signal_id"}
    if field not in allowed:
        return
    await run_write(
        f"MATCH (g:GoalNode {{id: $id}}) SET g.{field} = $val, g.updated_at = $now",
        {"id": goal_id, "val": value, "now": now},
    )


def _row_to_goal(g: dict) -> dict[str, Any]:
    return {
        "id": g.get("id", ""),
        "user_id": g.get("user_id", ""),
        "title": g.get("title", ""),
        "raw_statement": g.get("raw_statement", ""),
        "status": g.get("status", "vague"),
        "why": g.get("why", ""),
        "success_criteria": g.get("success_criteria", ""),
        "deadline": g.get("deadline", ""),
        "time_per_week": float(g.get("time_per_week") or 0),
        "current_level": g.get("current_level", ""),
        "main_blocker": g.get("main_blocker", ""),
        "progress_score": float(g.get("progress_score") or 0),
        "plan_id": g.get("plan_id", ""),
        "pending_question_signal_id": g.get("pending_question_signal_id", ""),
        "source": g.get("source", "manual"),
        "last_activity": g.get("last_activity", ""),
        "created_at": g.get("created_at", ""),
        "updated_at": g.get("updated_at", ""),
    }


# ── Clarification cycle ───────────────────────────────────────────────────────

async def run_clarification_cycle(user_id: str) -> int:
    """For every goal that still has gaps, ask the most useful next question
    as an inline AgentAction. The agent picks the question dynamically; there is
    no fixed sequence. Returns number of questions sent."""
    goals = await get_user_goals(user_id)
    sent = 0

    for goal in goals:
        if goal["status"] not in ("vague", "clarifying"):
            continue

        # If this goal already has a pending question, wait for the user to answer
        pending_signal_id = goal["pending_question_signal_id"]
        if pending_signal_id:
            action_rows = await run_query(
                "MATCH (a:AgentAction {id: $id}) RETURN a.status AS status",
                {"id": pending_signal_id},
            )
            if action_rows and action_rows[0].get("status") == "pending":
                continue

        gaps = _compute_gaps(goal)
        if not gaps:
            await _finalize_clarification(user_id, goal)
            continue

        action_id = await _send_clarification_question(user_id, goal, gaps)
        if action_id:
            await update_goal_field(goal["id"], "status", "clarifying")
            await update_goal_field(goal["id"], "pending_question_signal_id", action_id)
            sent += 1

    return sent


async def _pick_next_question(goal: dict[str, Any], gaps: list[str]) -> dict[str, Any] | None:
    """Ask the LLM to pick the most useful next question + craft contextual options."""
    known = {f: goal.get(f) or "—" for f in _GAP_FIELDS}
    gap_lines = "\n".join(f"  - {g}: {_GAP_DESCRIPTIONS[g]}" for g in gaps)

    prompt = f"""Goal: "{goal['title']}"
Original statement: {goal.get('raw_statement', '')}

Already known:
  why: {known['why']}
  success_criteria: {known['success_criteria']}
  deadline: {known['deadline']}
  time_per_week: {known['time_per_week']}
  current_level: {known['current_level']}
  main_blocker: {known['main_blocker']}

Missing fields (pick ONE):
{gap_lines}

Pick the field that, knowing what you already know, would most unblock writing
a real plan. Craft the question + 4-5 options now."""

    try:
        result = await generate_json(
            prompt,
            system_instruction=_NEXT_QUESTION_SYSTEM,
            temperature=0.3,
            model_name=get_agent_model(),
        )
        if not isinstance(result, dict):
            return None
        if result.get("field") not in gaps:
            return None
        if not isinstance(result.get("question"), str) or not result["question"].strip():
            return None
        opts = result.get("options")
        if not isinstance(opts, list) or len(opts) == 0:
            return None
        return result
    except Exception as exc:
        logger.warning("Could not pick next clarification question: %s", exc)
        return None


async def _send_clarification_question(
    user_id: str,
    goal: dict[str, Any],
    gaps: list[str],
) -> str | None:
    """Create an inline AgentAction asking the most useful next question.

    The LLM picks which gap to ask about and crafts the question + options.
    """
    from apps.ai.services.organizer import create_agent_actions

    picked = await _pick_next_question(goal, gaps)
    if not picked:
        return None

    field = picked["field"]
    question = picked["question"]
    options = picked["options"]

    action = {
        "type": "clarification_question",
        "title": question[:60],
        "description": question,
        "message": question,
        "visibility": "inline",
        "requires_response": True,
        "response_options": options,
        "deliver_at": "now",
        "context": json.dumps({"goal_id": goal["id"], "field": field}),
        "related_node_ids": [],
        "payload": {
            "kind": "goal_clarification",
            "goal_id": goal["id"],
            "field": field,
        },
    }

    action_ids = await create_agent_actions(user_id, [action])
    return action_ids[0] if action_ids else None


# ── Response value parsers (no fixed maps; pattern-based) ────────────────────

_DAYS_PATTERN = re.compile(r"^(\d+)_(day|days|week|weeks|month|months|year|years)$")


def _parse_response_value(field: str, value: str) -> str:
    """Convert a response value into the canonical form stored on the GoalNode."""
    if field == "time_per_week":
        # Try direct float parse: "4", "1.5"
        try:
            return str(float(value))
        except (ValueError, TypeError):
            # Fallback: pull first number out of any string like "3-5_hours"
            m = re.search(r"(\d+(?:\.\d+)?)", value or "")
            return str(float(m.group(1))) if m else "4.0"

    if field == "deadline":
        if value == "open_ended":
            return ""  # empty deadline = no fixed date
        m = _DAYS_PATTERN.match(value or "")
        if m:
            n = int(m.group(1))
            unit = m.group(2)
            multiplier = {
                "day": 1, "days": 1,
                "week": 7, "weeks": 7,
                "month": 30, "months": 30,
                "year": 365, "years": 365,
            }[unit]
            target = datetime.now(UTC) + timedelta(days=n * multiplier)
            return target.date().isoformat()
        return value  # leave as-is; plan generator falls back to default if unparseable

    return value


async def respond_to_action(
    action_id: str,
    user_id: str,
    response_value: str,
    response_label: str = "",
) -> dict[str, Any]:
    """Process a user's response to an inline AgentAction (clarification question).

    Writes the answered field on the GoalNode, recomputes gaps, and finalizes
    the goal if no gaps remain.
    """
    now = datetime.now(UTC).isoformat()

    rows = await run_query(
        "MATCH (a:AgentAction {id: $id, user_id: $uid}) "
        "RETURN a.payload AS payload, a.status AS status",
        {"id": action_id, "uid": user_id},
    )
    if not rows:
        return {"error": "Action not found"}

    if rows[0].get("status") != "pending":
        return {"error": "Action already responded"}

    try:
        payload = json.loads(rows[0].get("payload") or "{}")
    except Exception:
        return {"error": "Invalid action payload"}

    goal_id = payload.get("goal_id")
    field = payload.get("field")

    if not goal_id or not field:
        return {"error": "Missing goal context"}

    # Mark action as responded
    await run_write(
        "MATCH (a:AgentAction {id: $id}) "
        "SET a.status = 'responded', a.user_response = $resp, a.responded_at = $now, a.updated_at = $now",
        {"id": action_id, "resp": response_value, "now": now},
    )

    # Write the answered field on the goal
    field_value = _parse_response_value(field, response_value)
    # Prefer the human label for free-text fields when the response_value was a slug
    if field not in ("time_per_week", "deadline") and response_label:
        field_value = response_label

    await update_goal_field(goal_id, field, field_value)
    await update_goal_field(goal_id, "pending_question_signal_id", "")

    await run_write(
        "MATCH (g:GoalNode {id: $id}) SET g.last_activity = $now",
        {"id": goal_id, "now": now},
    )

    # Recompute gaps; finalize if everything is filled
    plan_generated = False
    goal = await get_goal(goal_id, user_id)
    if goal:
        remaining_gaps = _compute_gaps(goal)
        if not remaining_gaps:
            await _finalize_clarification(user_id, goal)
            plan_generated = True

    return {
        "goal_id": goal_id,
        "field_updated": field,
        "next_step": bool(remaining_gaps) if goal else False,
        "plan_generated": plan_generated,
    }


async def _finalize_clarification(user_id: str, goal: dict[str, Any]) -> None:
    """Goal is fully clarified — mark as clear and generate a plan."""
    await update_goal_field(goal["id"], "status", "clear")
    logger.info("Goal %s is now clear for user %s — generating plan", goal["id"], user_id)

    # Generate plan asynchronously so we don't block the reflection cycle
    asyncio.create_task(_generate_plan_for_goal(user_id, goal["id"]))

    # Inform the user via an ambient AgentAction
    from apps.ai.services.organizer import create_agent_actions
    await create_agent_actions(user_id, [{
        "type": "insight",
        "message": f"Entendí tu meta: '{goal['title']}'. Estoy armando tu plan personalizado ahora.",
        "visibility": "ambient",
        "deliver_at": "now",
        "context": f"goal_clarified:{goal['id']}",
        "related_node_ids": [],
        "payload": {"action_kind": "view_goal", "goal_id": goal["id"]},
    }])


# ── Plan generation ───────────────────────────────────────────────────────────

async def _generate_plan_for_goal(user_id: str, goal_id: str) -> None:
    """Auto-generate a realistic ActionPlan from a clear GoalNode."""
    try:
        goal = await get_goal(goal_id, user_id)
        if not goal or goal["status"] != "clear":
            return

        # Compute available weeks
        deadline_str = goal["deadline"]
        if deadline_str and deadline_str != "sin_fecha":
            try:
                deadline_dt = datetime.fromisoformat(deadline_str)
                weeks_available = max(1, (deadline_dt - datetime.now(UTC)).days // 7)
            except Exception:
                weeks_available = 26
        else:
            weeks_available = 26

        time_per_week = goal["time_per_week"] or 4.0
        total_hours_available = weeks_available * time_per_week * 0.8  # 20% buffer

        prompt = f"""Goal to plan:
Title: {goal['title']}
Why the user wants this: {goal['why']}
How they'll know they succeeded: {goal['success_criteria']}
Deadline: {goal['deadline']} ({weeks_available} weeks from now)
Hours available per week: {time_per_week}h
Total hours available: {total_hours_available:.0f}h (with 20% buffer)
Current level: {goal['current_level']}
Main blocker to address: {goal['main_blocker']}

Generate the plan now."""

        result = await generate_json(
            prompt,
            system_instruction=_PLAN_GEN_SYSTEM,
            temperature=0.2,
            model_name=get_agent_model(),
        )

        if not isinstance(result, dict):
            return

        if not result.get("feasible", True):
            # Plan not feasible — send an inline recalibration question
            from apps.ai.services.organizer import create_agent_actions
            await create_agent_actions(user_id, [{
                "type": "redirect",
                "message": f"Tu meta '{goal['title']}' necesita ajustes: {result.get('feasibility_note', 'el tiempo disponible no alcanza')}. ¿Ajustamos la fecha o las horas?",
                "visibility": "inline",
                "requires_response": True,
                "response_options": [
                    {"value": "extend_deadline", "label": "Extender la fecha límite"},
                    {"value": "increase_hours", "label": "Dedicar más horas/semana"},
                    {"value": "reduce_scope", "label": "Reducir el alcance de la meta"},
                ],
                "deliver_at": "now",
                "context": f"goal_infeasible:{goal_id}",
                "related_node_ids": [],
                "payload": {
                    "action_kind": "recalibrate_goal",
                    "goal_id": goal_id,
                },
            }])
            return

        # Create the ActionPlan
        plan_id = await _persist_plan(user_id, goal, result)
        if plan_id:
            await update_goal_field(goal_id, "plan_id", plan_id)
            await update_goal_field(goal_id, "status", "active")
            logger.info("Plan %s created for goal %s", plan_id, goal_id)

            from apps.ai.services.organizer import create_agent_actions
            total_tasks = sum(len(p.get("tasks", [])) for p in result.get("phases", []))
            await create_agent_actions(user_id, [{
                "type": "celebration",
                "message": f"Tu plan para '{goal['title']}' está listo: {len(result.get('phases', []))} fases, {total_tasks} tareas, ~{result.get('total_hours_estimated', 0):.0f}h en total.",
                "visibility": "ambient",
                "deliver_at": "now",
                "context": f"plan_created:{plan_id}",
                "related_node_ids": [],
                "payload": {"action_kind": "view_plan", "plan_id": plan_id},
            }])

    except Exception as exc:
        logger.error("Plan generation failed for goal %s: %s", goal_id, exc)


async def _persist_plan(
    user_id: str,
    goal: dict[str, Any],
    plan_data: dict[str, Any],
) -> str | None:
    """Write the generated plan as ActionPlan + PlanningTask nodes."""
    now = datetime.now(UTC).isoformat()
    plan_id = str(uuid.uuid4())

    plan_props = json.dumps({
        "title": plan_data.get("plan_title", goal["title"]),
        "description": plan_data.get("plan_description", ""),
        "status": "active",
        "goal_id": goal["id"],
        "total_hours_estimated": plan_data.get("total_hours_estimated", 0),
        "source": "goal_engine",
    })

    await run_write(
        """
        CREATE (p:EntityInstance {
          id: $id, entity_type: 'ActionPlan', user_id: $uid,
          name: $name, properties: $props,
          created_at: $now, updated_at: $now
        })
        """,
        {"id": plan_id, "uid": user_id,
         "name": plan_data.get("plan_title", goal["title"]),
         "props": plan_props, "now": now},
    )

    # Create tasks for each phase
    for phase_idx, phase in enumerate(plan_data.get("phases", [])[:4]):
        for task_idx, task in enumerate(phase.get("tasks", [])[:10]):
            task_id = str(uuid.uuid4())
            task_props = json.dumps({
                "status": "todo",
                "priority": task.get("priority", "medium"),
                "description": task.get("description", ""),
                "planId": plan_id,
                "phase": phase.get("title", f"Fase {phase_idx + 1}"),
                "phase_index": phase_idx,
                "task_index": task_idx,
                "estimated_hours": task.get("estimated_hours", 1),
                "task_type": task.get("type", "learn"),
                "milestone": phase.get("milestone", ""),
            })
            await run_write(
                """
                CREATE (t:EntityInstance {
                  id: $id, entity_type: 'PlanningTask', user_id: $uid,
                  name: $name, properties: $props,
                  created_at: $now, updated_at: $now
                })
                """,
                {"id": task_id, "uid": user_id,
                 "name": task.get("title", "Tarea"),
                 "props": task_props, "now": now},
            )

    return plan_id


# ── Goal detection from behavior ──────────────────────────────────────────────

async def detect_implicit_goals(user_id: str) -> list[dict[str, Any]]:
    """Scan behavior to find goals the user hasn't explicitly stated."""
    existing_titles = {g["title"].lower() for g in await get_user_goals(user_id)}

    # Gather signals
    chat_rows, task_rows, note_rows = await asyncio.gather(
        run_query(
            """
            MATCH (s:ChatSession {user_id: $uid})-[:HAS_MESSAGE]->(m:ChatMessage)
            WHERE m.role = 'user'
            RETURN m.content AS content ORDER BY m.timestamp DESC LIMIT 30
            """,
            {"uid": user_id},
        ),
        run_query(
            """
            MATCH (t:EntityInstance {entity_type: 'PlanningTask', user_id: $uid})
            RETURN t.name AS name, t.properties AS props
            ORDER BY t.created_at DESC LIMIT 20
            """,
            {"uid": user_id},
        ),
        run_query(
            """
            MATCH (d:Deck {user_id: $uid})-[:CONTAINS]->(f:Flashcard)
            WHERE f.archived IS NULL OR f.archived = false
            RETURN f.front AS title, f.back AS content
            ORDER BY f.updated_at DESC LIMIT 15
            """,
            {"uid": user_id},
        ),
    )

    chat_snippets = [r.get("content", "")[:200] for r in chat_rows]
    task_names = [r.get("name", "") for r in task_rows]
    note_titles = [r.get("title", "") for r in note_rows]

    prompt = f"""User's chat messages (recent):
{json.dumps(chat_snippets, ensure_ascii=False, indent=2)}

Task names:
{json.dumps(task_names, ensure_ascii=False, indent=2)}

Note titles:
{json.dumps(note_titles, ensure_ascii=False, indent=2)}

Detect implicit goals from this behavior."""

    try:
        result = await generate_json(
            prompt,
            system_instruction=_GOAL_DETECT_SYSTEM,
            temperature=0.3,
            model_name=get_agent_model(),
        )
        detected = result.get("detected_goals", [])

        # Filter out goals we already know about
        new_goals = [
            g for g in detected
            if g.get("title", "").lower() not in existing_titles
            and g.get("confidence") in ("high", "medium")
        ]
        return new_goals
    except Exception as exc:
        logger.error("Goal detection failed for user %s: %s", user_id, exc)
        return []


# ── Progress scoring ──────────────────────────────────────────────────────────

async def update_goal_progress(user_id: str) -> None:
    """Recompute progress_score for all active goals from their plan's task completion."""
    active_goals = [g for g in await get_user_goals(user_id) if g["status"] == "active" and g["plan_id"]]

    for goal in active_goals:
        plan_id = goal["plan_id"]
        rows = await run_query(
            """
            MATCH (t:EntityInstance {entity_type: 'PlanningTask', user_id: $uid})
            WHERE t.properties CONTAINS $plan_id
            RETURN count(t) AS total,
                   sum(CASE WHEN t.properties CONTAINS '"done"' THEN 1 ELSE 0 END) AS done
            """,
            {"uid": user_id, "plan_id": plan_id},
        )
        if rows:
            total = int(rows[0].get("total") or 0)
            done = int(rows[0].get("done") or 0)
            score = round((done / total) * 100, 1) if total > 0 else 0.0
            await update_goal_field(goal["id"], "progress_score", str(score))

            # Check if goal is achieved (> 95% completion)
            if score >= 95.0:
                await update_goal_field(goal["id"], "status", "achieved")
                from apps.ai.services.organizer import create_agent_actions
                await create_agent_actions(user_id, [{
                    "type": "celebration",
                    "message": f"¡Lograste tu meta: '{goal['title']}'! 🎉 {done}/{total} tareas completadas.",
                    "visibility": "ambient",
                    "deliver_at": "now",
                    "context": f"goal_achieved:{goal['id']}",
                    "related_node_ids": [],
                    "payload": {"action_kind": "view_goal", "goal_id": goal["id"]},
                }])


# ── Signal effectiveness tracking ─────────────────────────────────────────────

async def track_signal_effectiveness(user_id: str) -> None:
    """For AgentActions sent 24-72h ago, check if the user acted on them.

    Marks was_effective=true if the user had related activity after the action.
    Feeds back into UserModel behavior_patterns via next reflection cycle.
    """
    window_start = (datetime.now(UTC) - timedelta(hours=72)).isoformat()
    window_end = (datetime.now(UTC) - timedelta(hours=24)).isoformat()

    actions = await run_query(
        """
        MATCH (a:AgentAction {user_id: $uid})
        WHERE a.status IN ['pending', 'responded', 'dismissed', 'applied']
          AND a.created_at >= $start AND a.created_at <= $end
          AND a.was_effective IS NULL
          AND a.visibility <> 'silent'
        RETURN a.id AS id, a.status AS status, a.type AS type,
               a.related_node_ids AS node_ids, a.created_at AS created_at
        """,
        {"uid": user_id, "start": window_start, "end": window_end},
    )

    now = datetime.now(UTC).isoformat()
    for sig in actions:
        effective = False

        if sig.get("status") in ("responded", "applied"):
            effective = True
        elif sig.get("status") == "dismissed":
            effective = False
        else:
            node_ids_raw = sig.get("node_ids", "[]")
            try:
                node_ids = json.loads(node_ids_raw) if isinstance(node_ids_raw, str) else node_ids_raw
            except Exception:
                node_ids = []

            if node_ids:
                activity = await run_query(
                    """
                    MATCH (e:InteractionEvent {user_id: $uid})
                    WHERE e.target_id IN $node_ids AND e.timestamp >= $created_at
                    RETURN count(e) AS cnt
                    """,
                    {"uid": user_id, "node_ids": node_ids, "created_at": sig["created_at"]},
                )
                effective = int((activity[0].get("cnt") or 0)) > 0

        await run_write(
            "MATCH (a:AgentAction {id: $id}) SET a.was_effective = $eff, a.effectiveness_checked_at = $now",
            {"id": sig["id"], "eff": effective, "now": now},
        )
