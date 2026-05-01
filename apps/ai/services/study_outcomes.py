"""Study outcomes — record and query what students actually do in study sessions.

Each completed study activity (quiz, flashcard session, reading, practice) is
stored as a (:StudyOutcome) node linked to the task and user.  These outcomes
drive plan adaptation and proactive notifications.
"""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from core.db import run_query, run_write

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ─── Write ─────────────────────────────────────────────────────────────────────

async def record_outcome(
    user_id: str,
    task_id: str,
    outcome_type: str,          # "quiz" | "flashcard" | "reading" | "practice"
    data: dict[str, Any],
) -> str:
    """Persist a study outcome.  Returns the outcome node id."""
    outcome_id = str(uuid.uuid4())
    now = _now()
    await run_write(
        """
        CREATE (o:StudyOutcome {
            id: $id,
            user_id: $uid,
            task_id: $task_id,
            outcome_type: $otype,
            data: $data,
            completed_at: $now
        })
        """,
        {
            "id": outcome_id,
            "uid": user_id,
            "task_id": task_id,
            "otype": outcome_type,
            "data": json.dumps(data),
            "now": now,
        },
    )
    # Link to task if it exists
    await run_write(
        """
        MATCH (t:EntityInstance {id: $task_id})
        MATCH (o:StudyOutcome {id: $oid})
        MERGE (t)-[:HAS_OUTCOME]->(o)
        """,
        {"task_id": task_id, "oid": outcome_id},
    )
    logger.info("Recorded %s outcome %s for task %s (user %s)", outcome_type, outcome_id, task_id, user_id)
    return outcome_id


# ─── Read ──────────────────────────────────────────────────────────────────────

async def get_outcomes_for_user(
    user_id: str,
    plan_id: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return recent study outcomes, optionally filtered to tasks in a plan."""
    if plan_id:
        rows = await run_query(
            """
            MATCH (t:EntityInstance:PlanningTask)
            WHERE t.properties CONTAINS $plan_id AND t.properties CONTAINS $uid
            MATCH (t)-[:HAS_OUTCOME]->(o:StudyOutcome {user_id: $uid})
            RETURN o.id AS id, o.task_id AS task_id, o.outcome_type AS outcome_type,
                   o.data AS data, o.completed_at AS completed_at,
                   t.properties AS task_props
            ORDER BY o.completed_at DESC
            LIMIT $limit
            """,
            {"uid": user_id, "plan_id": plan_id, "limit": limit},
        )
    else:
        rows = await run_query(
            """
            MATCH (o:StudyOutcome {user_id: $uid})
            OPTIONAL MATCH (t:EntityInstance {id: o.task_id})
            RETURN o.id AS id, o.task_id AS task_id, o.outcome_type AS outcome_type,
                   o.data AS data, o.completed_at AS completed_at,
                   t.properties AS task_props
            ORDER BY o.completed_at DESC
            LIMIT $limit
            """,
            {"uid": user_id, "limit": limit},
        )

    results = []
    for r in rows:
        raw_data = r.get("data") or "{}"
        try:
            data = json.loads(raw_data) if isinstance(raw_data, str) else raw_data
        except json.JSONDecodeError:
            data = {}
        task_props = {}
        if r.get("task_props"):
            try:
                task_props = json.loads(r["task_props"]) if isinstance(r["task_props"], str) else r["task_props"]
            except json.JSONDecodeError:
                pass
        results.append({
            "id": r["id"],
            "task_id": r["task_id"],
            "task_title": task_props.get("title", ""),
            "outcome_type": r["outcome_type"],
            "data": data,
            "completed_at": r["completed_at"],
        })
    return results


async def get_plan_performance_summary(user_id: str, plan_id: str) -> dict[str, Any]:
    """Aggregate performance metrics for a plan: completion rate, avg quiz score, etc."""
    # Fetch all tasks in the plan
    task_rows = await run_query(
        """
        MATCH (t:EntityInstance:PlanningTask)
        WHERE t.properties CONTAINS $plan_id AND t.properties CONTAINS $uid
        RETURN t.id AS id, t.properties AS props
        """,
        {"plan_id": plan_id, "uid": user_id},
    )

    tasks: list[dict] = []
    for r in task_rows:
        try:
            props = json.loads(r["props"]) if isinstance(r["props"], str) else r["props"]
        except json.JSONDecodeError:
            props = {}
        if props.get("userId") == user_id and props.get("planId") == plan_id:
            tasks.append({"id": r["id"], "props": props})

    total = len(tasks)
    done = sum(1 for t in tasks if t["props"].get("status") == "done")

    # Fetch outcomes for these tasks
    task_ids = [t["id"] for t in tasks]
    outcomes: list[dict] = []
    if task_ids:
        outcome_rows = await run_query(
            """
            MATCH (o:StudyOutcome {user_id: $uid})
            WHERE o.task_id IN $task_ids
            RETURN o.outcome_type AS otype, o.data AS data, o.completed_at AS completed_at
            ORDER BY o.completed_at DESC
            """,
            {"uid": user_id, "task_ids": task_ids},
        )
        for r in outcome_rows:
            try:
                data = json.loads(r["data"]) if isinstance(r["data"], str) else r["data"]
            except json.JSONDecodeError:
                data = {}
            outcomes.append({"type": r["otype"], "data": data, "at": r["completed_at"]})

    # Compute quiz average
    quiz_scores = [
        o["data"].get("score_pct", 0)
        for o in outcomes
        if o["type"] == "quiz" and "score_pct" in o["data"]
    ]
    avg_quiz = round(sum(quiz_scores) / len(quiz_scores)) if quiz_scores else None

    # Flashcard review count
    flashcard_sessions = sum(1 for o in outcomes if o["type"] == "flashcard")
    total_cards_reviewed = sum(
        o["data"].get("cards_reviewed", 0) for o in outcomes if o["type"] == "flashcard"
    )

    return {
        "plan_id": plan_id,
        "total_tasks": total,
        "completed_tasks": done,
        "completion_pct": round((done / total) * 100) if total else 0,
        "avg_quiz_score": avg_quiz,
        "quiz_sessions": len(quiz_scores),
        "flashcard_sessions": flashcard_sessions,
        "total_cards_reviewed": total_cards_reviewed,
        "total_outcomes": len(outcomes),
        "recent_outcomes": outcomes[:5],
    }
