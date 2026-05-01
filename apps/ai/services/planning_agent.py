"""Planning intelligence sub-agent.

Analyzes all active plans, task velocity, engagement patterns, and deadlines.
Produces:
  - At-risk plan detection (before they fail, not after)
  - Capacity analysis (too many competing goals)
  - Task-level interventions (reschedule, reprioritize, split)
  - Goal-task alignment checks

Posts results to the agent bus for the master orchestrator to consume.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from core.db import run_query
from apps.ai.services.llm import generate_json, get_agent_model
from apps.ai.services.agent_bus import post_agent_summary

logger = logging.getLogger(__name__)

_PLANNING_SYSTEM = """\
You are a planning intelligence agent for Latzu, a personal knowledge platform.

Analyze the user's plans and tasks to detect problems BEFORE they cause failure.
Be direct. If plans are overambitious, say so. If velocity is too low, name it.

Return ONLY a valid JSON object with these exact keys:
- insights: array of strings — specific, concrete observations (max 5)
- at_risk_plans: array of {plan_id, plan_title, reason, severity: "critical"|"warning"|"info"}
- recommendations: array of {type: "reschedule"|"drop"|"prioritize"|"split", task_id?, plan_id?, reason, urgency: "high"|"medium"|"low"}
- capacity_status: "overloaded"|"optimal"|"underutilized"
- capacity_note: string — one sentence on the user's current bandwidth
- goal_alignment_gaps: array of strings — goals stated in profile with no active tasks/plans
"""


async def run_planning_cycle(user_id: str) -> dict[str, Any]:
    """Run the planning intelligence cycle and post results to agent bus."""
    try:
        plans, tasks, outcomes, user_model_data = await _gather_context(user_id)
        now_str = datetime.now(UTC).isoformat()

        prompt = f"""Current date/time: {now_str}

Active plans:
{json.dumps(plans[:20], ensure_ascii=False, indent=2)}

All tasks (active and recently completed):
{json.dumps(tasks[:40], ensure_ascii=False, indent=2)}

Recent study outcomes:
{json.dumps(outcomes[:20], ensure_ascii=False, indent=2)}

User's stated goals (from world model):
{json.dumps(user_model_data.get("long_term_goals", []))}
Current focus: {user_model_data.get("current_focus", "unknown")}
Known blockers: {json.dumps(user_model_data.get("blockers", []))}

Analyze plans and generate intelligence."""

        result = await generate_json(prompt, system_instruction=_PLANNING_SYSTEM, temperature=0.2, model_name=get_agent_model())
        if not isinstance(result, dict):
            result = {}

        insights = result.get("insights") or []
        recommendations = result.get("recommendations") or []
        metadata = {
            "at_risk_plans": result.get("at_risk_plans") or [],
            "capacity_status": result.get("capacity_status") or "unknown",
            "capacity_note": result.get("capacity_note") or "",
            "goal_alignment_gaps": result.get("goal_alignment_gaps") or [],
            "total_plans_analyzed": len(plans),
            "total_tasks_analyzed": len(tasks),
        }

        await post_agent_summary("planning", user_id, insights, recommendations, metadata)
        logger.info("Planning agent done for user %s: %d insights", user_id, len(insights))
        return {"insights": insights, "recommendations": recommendations, "metadata": metadata}

    except Exception as exc:
        logger.error("Planning agent failed for user %s: %s", user_id, exc)
        return {"insights": [], "recommendations": [], "metadata": {}}


async def _gather_context(user_id: str) -> tuple:
    from apps.ai.services.organizer import get_or_create_user_model

    plans_task = asyncio.create_task(run_query(
        """
        MATCH (p:EntityInstance {entity_type: 'ActionPlan', user_id: $uid})
        RETURN p.id AS id, p.name AS name, p.properties AS properties,
               p.created_at AS created_at, p.updated_at AS updated_at
        ORDER BY p.updated_at DESC LIMIT 20
        """,
        {"uid": user_id},
    ))

    tasks_task = asyncio.create_task(run_query(
        """
        MATCH (t:EntityInstance {entity_type: 'PlanningTask', user_id: $uid})
        RETURN t.id AS id, t.name AS name, t.properties AS properties,
               t.created_at AS created_at, t.updated_at AS updated_at
        ORDER BY t.updated_at DESC LIMIT 50
        """,
        {"uid": user_id},
    ))

    outcomes_task = asyncio.create_task(run_query(
        """
        MATCH (o:StudyOutcome {user_id: $uid})
        RETURN o.task_id AS task_id, o.outcome_type AS outcome_type,
               o.data AS data, o.created_at AS created_at
        ORDER BY o.created_at DESC LIMIT 20
        """,
        {"uid": user_id},
    ))

    model_task = asyncio.create_task(get_or_create_user_model(user_id))

    raw_plans, raw_tasks, outcomes, user_model_data = await asyncio.gather(
        plans_task, tasks_task, outcomes_task, model_task
    )

    plans = _parse_entities(raw_plans)
    tasks = _parse_entities(raw_tasks)
    return plans, tasks, outcomes, user_model_data


def _parse_entities(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for r in rows:
        props = r.get("properties") or "{}"
        if isinstance(props, str):
            try:
                props = json.loads(props)
            except Exception:
                props = {}
        result.append({
            "id": r.get("id", ""),
            "name": r.get("name", ""),
            "created_at": r.get("created_at", ""),
            "updated_at": r.get("updated_at", ""),
            **{k: v for k, v in props.items() if k in (
                "status", "priority", "due_date", "planId", "description",
                "content", "score", "velocity", "completion_pct",
            )},
        })
    return result
