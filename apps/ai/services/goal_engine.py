"""Goal Achievement Engine — the north star of the Latzu multi-agent system.

Every agent exists to serve one objective: help the user achieve their goals.

Architecture:
  GoalNode  — a first-class Neo4j node with lifecycle: vague → clarifying → clear → active → achieved
  Clarification cycle  — one question per reflection, answered via bidirectional FocusSignal
  Plan generation  — when a goal is clear, auto-generate a realistic ActionPlan
  Effectiveness tracking  — observe if signals led to action, calibrate future behavior

Clarification sequence (6 steps, one per reflection cycle):
  0. why          → "¿Para qué quieres lograr esto?"
  1. success      → "¿Cómo sabrás que lo lograste?"
  2. deadline     → "¿Para cuándo?"
  3. time_per_week→ "¿Cuántas horas/semana puedes dedicar?"
  4. current_level→ "¿Cuál es tu nivel actual?"
  5. blocker      → "¿Qué te ha frenado antes?"
  → status becomes "clear" → plan generation triggered
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from core.db import run_query, run_write
from apps.ai.services.llm import generate_json, get_agent_model

logger = logging.getLogger(__name__)

# ── Clarification question definitions ───────────────────────────────────────

_CLARIFICATION_STEPS = [
    {
        "field": "why",
        "question_template": "¿Para qué quieres {title}? Entender el porqué me ayuda a armar un plan que realmente funcione.",
        "options": [
            {"value": "trabajo", "label": "Para conseguir trabajo o avanzar en mi carrera"},
            {"value": "proyecto", "label": "Para un proyecto personal o emprendimiento"},
            {"value": "estudios", "label": "Para mis estudios o exámenes"},
            {"value": "desarrollo", "label": "Por desarrollo personal o curiosidad"},
            {"value": "otro", "label": "Por otro motivo (lo explicaré en chat)"},
        ],
    },
    {
        "field": "success_criteria",
        "question_template": "¿Cómo sabrás exactamente que lograste '{title}'?",
        "options": [
            {"value": "poder_hacer", "label": "Cuando pueda hacer algo específico sin ayuda"},
            {"value": "proyecto_real", "label": "Cuando termine un proyecto o producto real"},
            {"value": "certificacion", "label": "Cuando obtenga una certificación o apruebe un examen"},
            {"value": "trabajo", "label": "Cuando consiga el trabajo o cliente que quiero"},
            {"value": "yo_sabre", "label": "Lo sabré cuando llegue, es más intuitivo"},
        ],
    },
    {
        "field": "deadline",
        "question_template": "¿Para cuándo quieres tener '{title}' logrado?",
        "options": [
            {"value": "1_mes", "label": "En 1 mes"},
            {"value": "3_meses", "label": "En 3 meses"},
            {"value": "6_meses", "label": "En 6 meses"},
            {"value": "1_ano", "label": "En 1 año"},
            {"value": "sin_fecha", "label": "Sin fecha fija, a mi ritmo"},
        ],
    },
    {
        "field": "time_per_week",
        "question_template": "¿Cuántas horas a la semana puedes dedicarle a '{title}' de manera realista?",
        "options": [
            {"value": "1-2", "label": "1–2 horas (poco tiempo, lo sé)"},
            {"value": "3-5", "label": "3–5 horas (ritmo moderado)"},
            {"value": "6-10", "label": "6–10 horas (comprometido)"},
            {"value": "10+", "label": "Más de 10 horas (prioridad alta)"},
        ],
    },
    {
        "field": "current_level",
        "question_template": "¿Cómo describirías tu nivel actual con '{title}'?",
        "options": [
            {"value": "cero", "label": "Cero experiencia, empiezo desde cero"},
            {"value": "basico", "label": "Algo básico, he tocado el tema"},
            {"value": "intermedio", "label": "Nivel intermedio, tengo bases sólidas"},
            {"value": "avanzado_gaps", "label": "Avanzado pero con gaps específicos"},
        ],
    },
    {
        "field": "main_blocker",
        "question_template": "¿Qué te ha frenado antes cuando intentaste avanzar en algo similar?",
        "options": [
            {"value": "tiempo", "label": "Falta de tiempo — siempre hay otras cosas"},
            {"value": "inicio", "label": "No sé por dónde empezar"},
            {"value": "motivacion", "label": "Pierdo motivación a los pocos días"},
            {"value": "dificultad", "label": "Se pone difícil y me rindo"},
            {"value": "primera_vez", "label": "Primera vez que lo intento, sin historial"},
        ],
    },
]

_DEADLINE_MAP = {
    "1_mes": 30,
    "3_meses": 90,
    "6_meses": 180,
    "1_ano": 365,
    "sin_fecha": 365,
}

_TIME_MAP = {
    "1-2": 1.5,
    "3-5": 4.0,
    "6-10": 8.0,
    "10+": 12.0,
}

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
          clarification_step: 0,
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
               "progress_score", "clarification_step", "pending_question_signal_id"}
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
        "clarification_step": int(g.get("clarification_step") or 0),
        "pending_question_signal_id": g.get("pending_question_signal_id", ""),
        "source": g.get("source", "manual"),
        "last_activity": g.get("last_activity", ""),
        "created_at": g.get("created_at", ""),
        "updated_at": g.get("updated_at", ""),
    }


# ── Clarification cycle ───────────────────────────────────────────────────────

async def run_clarification_cycle(user_id: str) -> int:
    """For every goal that needs clarification, send the next question as an inline AgentAction.

    Returns number of questions sent.
    """
    goals = await get_user_goals(user_id)
    sent = 0

    for goal in goals:
        if goal["status"] not in ("vague", "clarifying"):
            continue

        step = goal["clarification_step"]

        # If this goal already has a pending question action, check if answered
        pending_signal_id = goal["pending_question_signal_id"]
        if pending_signal_id:
            action_rows = await run_query(
                "MATCH (a:AgentAction {id: $id}) RETURN a.status AS status",
                {"id": pending_signal_id},
            )
            if action_rows and action_rows[0].get("status") == "pending":
                continue  # Still waiting for the user to answer

        if step >= len(_CLARIFICATION_STEPS):
            await _finalize_clarification(user_id, goal)
            continue

        action_id = await _send_clarification_question(user_id, goal, step)
        if action_id:
            await update_goal_field(goal["id"], "status", "clarifying")
            await update_goal_field(goal["id"], "pending_question_signal_id", action_id)
            sent += 1

    return sent


async def _send_clarification_question(
    user_id: str,
    goal: dict[str, Any],
    step: int,
) -> str | None:
    """Create an inline AgentAction with response options for the clarification step."""
    from apps.ai.services.organizer import create_agent_actions

    step_def = _CLARIFICATION_STEPS[step]
    question = step_def["question_template"].format(title=goal["title"])
    options = step_def["options"]

    action = {
        "type": "clarification_question",
        "title": question[:60],
        "description": question,
        "message": question,
        "visibility": "inline",
        "requires_response": True,
        "response_options": options,
        "deliver_at": "now",
        "context": json.dumps({
            "goal_id": goal["id"],
            "clarification_step": step,
            "field": step_def["field"],
        }),
        "related_node_ids": [],
        "payload": {
            "kind": "goal_clarification",
            "goal_id": goal["id"],
            "step": step,
            "field": step_def["field"],
        },
    }

    action_ids = await create_agent_actions(user_id, [action])
    return action_ids[0] if action_ids else None


async def respond_to_action(
    action_id: str,
    user_id: str,
    response_value: str,
    response_label: str = "",
) -> dict[str, Any]:
    """Process a user's response to an inline AgentAction (clarification question).

    Updates the relevant GoalNode field and advances the clarification step.
    Returns {"next_step": bool, "goal_id": str, "plan_generated": bool}.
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
    step = int(payload.get("step", 0))

    if not goal_id or not field:
        return {"error": "Missing goal context"}

    # Mark action as responded
    await run_write(
        "MATCH (a:AgentAction {id: $id}) "
        "SET a.status = 'responded', a.user_response = $resp, a.responded_at = $now, a.updated_at = $now",
        {"id": action_id, "resp": response_value, "now": now},
    )

    # Update the goal field
    field_value = response_label or response_value
    if field == "time_per_week":
        field_value = str(_TIME_MAP.get(response_value, 4.0))
    elif field == "deadline":
        days = _DEADLINE_MAP.get(response_value, 180)
        target = datetime.now(UTC) + timedelta(days=days)
        field_value = target.date().isoformat()

    await update_goal_field(goal_id, field, field_value)
    await update_goal_field(goal_id, "clarification_step", str(step + 1))
    await update_goal_field(goal_id, "pending_question_signal_id", "")

    # Update last_activity
    await run_write(
        "MATCH (g:GoalNode {id: $id}) SET g.last_activity = $now",
        {"id": goal_id, "now": now},
    )

    # Check if clarification complete
    plan_generated = False
    if step + 1 >= len(_CLARIFICATION_STEPS):
        goal = await get_goal(goal_id, user_id)
        if goal:
            await _finalize_clarification(user_id, goal)
            plan_generated = True

    return {
        "goal_id": goal_id,
        "field_updated": field,
        "next_step": step + 1 < len(_CLARIFICATION_STEPS),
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
