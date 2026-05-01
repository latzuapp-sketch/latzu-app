"""Plan Health service — deterministic scoring of ActionPlans.

Computes a 0-100 health score for each plan based on:
  - Task completion velocity vs expected pace (deadline-aware)
  - Days since last activity
  - Completion percentage vs time elapsed

Status thresholds:
  >= 75  → on_track
  >= 50  → at_risk
  >= 25  → derailing
  < 25   → abandoned

Called:
  - On demand via plan_health(plan_id) GraphQL query (reads cache or computes)
  - Forced via refresh_plan_health mutation
  - During deep reflection for all active plans
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from core.db import run_query, run_write

logger = logging.getLogger(__name__)

_THRESHOLDS = {"on_track": 75, "at_risk": 50, "derailing": 25}


# ── Public API ────────────────────────────────────────────────────────────────

async def compute_plan_health(plan_id: str) -> dict[str, Any] | None:
    """Compute, persist, and return health metrics for one plan."""
    plan_row = await run_query(
        "MATCH (p:EntityInstance:ActionPlan {id: $id}) "
        "RETURN p.properties AS props, p.created_at AS created_at",
        {"id": plan_id},
    )
    if not plan_row:
        return None

    plan_props_raw = plan_row[0].get("props") or "{}"
    plan_props: dict = json.loads(plan_props_raw) if isinstance(plan_props_raw, str) else plan_props_raw
    created_at_str: str = plan_row[0].get("created_at") or datetime.now(UTC).isoformat()

    # Tasks — substring match on properties JSON, then Python-side filter
    task_rows = await run_query(
        "MATCH (t:EntityInstance:PlanningTask) "
        "WHERE t.properties CONTAINS $plan_id "
        "RETURN t.id AS id, t.properties AS props, t.updated_at AS updated_at",
        {"plan_id": plan_id},
    )
    tasks = _parse_tasks(task_rows, plan_id)

    health = _compute_metrics(plan_id, plan_props, created_at_str, tasks)
    await _persist(health)
    return health


async def get_plan_health(plan_id: str) -> dict[str, Any] | None:
    """Return cached PlanHealth from Neo4j, or compute fresh if not found."""
    rows = await run_query(
        "MATCH (h:PlanHealth {plan_id: $plan_id}) RETURN h",
        {"plan_id": plan_id},
    )
    if rows:
        return _row_to_dict(rows[0]["h"])
    return await compute_plan_health(plan_id)


async def get_all_plan_health(user_id: str) -> list[dict[str, Any]]:
    """Return cached health for all plans owned by user (worst-score first)."""
    rows = await run_query(
        "MATCH (h:PlanHealth {user_id: $uid}) RETURN h ORDER BY h.score ASC",
        {"uid": user_id},
    )
    return [_row_to_dict(r["h"]) for r in rows]


async def refresh_all_active_plans(user_id: str) -> int:
    """Recompute health for all active plans belonging to user. Returns count refreshed."""
    rows = await run_query(
        "MATCH (p:EntityInstance:ActionPlan) "
        "WHERE p.properties CONTAINS $uid "
        "RETURN p.id AS id, p.properties AS props",
        {"uid": user_id},
    )
    count = 0
    for row in rows:
        raw = row.get("props") or "{}"
        props: dict = json.loads(raw) if isinstance(raw, str) else raw
        if props.get("status") != "completed" and props.get("userId") == user_id:
            try:
                await compute_plan_health(row["id"])
                count += 1
            except Exception as e:
                logger.warning("Failed to compute health for plan %s: %s", row["id"], e)
    return count


# ── Core computation ──────────────────────────────────────────────────────────

def _parse_tasks(task_rows: list[dict], plan_id: str) -> list[dict]:
    result = []
    for row in task_rows:
        raw = row.get("props") or "{}"
        props: dict = json.loads(raw) if isinstance(raw, str) else raw
        if props.get("planId") != plan_id:
            continue
        result.append({
            "id": row.get("id"),
            "status": props.get("status", "todo"),
            "dueDate": props.get("dueDate"),
            "updated_at": row.get("updated_at"),
        })
    return result


def _compute_metrics(
    plan_id: str,
    plan_props: dict,
    created_at_str: str,
    tasks: list[dict],
) -> dict[str, Any]:
    now = datetime.now(UTC)

    try:
        created_at = datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))
    except Exception:
        created_at = now

    total_tasks = len(tasks)
    done_tasks = sum(1 for t in tasks if t["status"] == "done")
    in_progress = sum(1 for t in tasks if t["status"] == "in_progress")
    completion_pct = (done_tasks / total_tasks * 100.0) if total_tasks > 0 else 0.0

    # Deadline analysis
    due_date_str = plan_props.get("dueDate")
    days_remaining: int | None = None
    expected_pct: float = 0.0
    if due_date_str:
        try:
            due_date = datetime.fromisoformat(due_date_str + "T23:59:59+00:00")
            total_days = max(1, (due_date - created_at).days)
            elapsed_days = max(0, (now - created_at).days)
            days_remaining = max(0, (due_date - now).days)
            expected_pct = min(100.0, elapsed_days / total_days * 100.0)
        except Exception:
            pass

    # Last activity
    days_since_activity = _days_since_activity(tasks, created_at, now)

    # Recent velocity (tasks done in last 7 days)
    week_ago = now - timedelta(days=7)
    recent_done = sum(
        1 for t in tasks
        if t["status"] == "done" and t.get("updated_at") and
        _parse_ts(t["updated_at"], now) >= week_ago
    )

    # Projected completion
    projected_completion: str | None = None
    if total_tasks > 0 and done_tasks < total_tasks and recent_done > 0:
        weeks_needed = (total_tasks - done_tasks) / recent_done
        projected = now + timedelta(weeks=weeks_needed)
        projected_completion = projected.date().isoformat()

    # Score
    score, risk_factors = _score(
        total_tasks, completion_pct, expected_pct,
        days_since_activity, days_remaining,
    )

    status = _status(score)
    recommendation = _recommendation(status, completion_pct, days_since_activity, days_remaining)

    user_id = plan_props.get("userId", "")

    return {
        "plan_id": plan_id,
        "user_id": user_id,
        "score": round(score, 1),
        "status": status,
        "total_tasks": total_tasks,
        "done_tasks": done_tasks,
        "in_progress_tasks": in_progress,
        "completion_pct": round(completion_pct, 1),
        "days_remaining": days_remaining,
        "projected_completion": projected_completion,
        "days_since_activity": days_since_activity,
        "risk_factors": risk_factors,
        "recommendation": recommendation,
        "updated_at": now.isoformat(),
    }


def _score(
    total_tasks: int,
    completion_pct: float,
    expected_pct: float,
    days_since_activity: int,
    days_remaining: int | None,
) -> tuple[float, list[str]]:
    score = 100.0
    risk_factors: list[str] = []

    if total_tasks == 0:
        score -= 15
        risk_factors.append("Sin tareas creadas en el plan")

    if expected_pct > 5:
        behind = expected_pct - completion_pct
        if behind > 10:
            penalty = min(40, behind * 0.7)
            score -= penalty
            risk_factors.append(
                f"Progreso {round(completion_pct)}% vs esperado {round(expected_pct)}%"
            )

    if days_since_activity > 14:
        penalty = min(35, days_since_activity * 1.5)
        score -= penalty
        risk_factors.append(f"Sin actividad hace {days_since_activity} días")
    elif days_since_activity > 7:
        score -= 10
        risk_factors.append(f"Poca actividad ({days_since_activity} días sin cambios)")

    if days_remaining is not None and days_remaining < 3 and completion_pct < 80:
        score -= 20
        risk_factors.append(
            f"Plazo inminente: {days_remaining} días y {round(completion_pct)}% completado"
        )

    return max(0.0, min(100.0, score)), risk_factors


def _status(score: float) -> str:
    if score >= _THRESHOLDS["on_track"]:
        return "on_track"
    if score >= _THRESHOLDS["at_risk"]:
        return "at_risk"
    if score >= _THRESHOLDS["derailing"]:
        return "derailing"
    return "abandoned"


def _recommendation(
    status: str,
    completion_pct: float,
    days_since_activity: int,
    days_remaining: int | None,
) -> str:
    if days_since_activity > 14:
        return f"Retoma el plan — {days_since_activity} días sin actividad"
    if status == "on_track":
        return f"¡Vas bien! {round(completion_pct)}% completado"
    if status == "at_risk":
        if days_remaining is not None and days_remaining < 7:
            return f"Acelera: solo {days_remaining} días restantes"
        return "Aumenta tu ritmo para mantenerte en el plan"
    if status == "derailing":
        return "Plan en riesgo — prioriza las tareas más importantes ahora"
    return "Considera retomar o redefinir este plan"


# ── Persistence ───────────────────────────────────────────────────────────────

async def _persist(health: dict[str, Any]) -> None:
    health_id = f"ph_{health['plan_id']}"
    await run_write(
        """
        MERGE (h:PlanHealth {id: $id})
        SET h.plan_id          = $plan_id,
            h.user_id          = $user_id,
            h.score            = $score,
            h.status           = $status,
            h.total_tasks      = $total_tasks,
            h.done_tasks       = $done_tasks,
            h.in_progress_tasks = $in_progress_tasks,
            h.completion_pct   = $completion_pct,
            h.days_remaining   = $days_remaining,
            h.projected_completion = $projected_completion,
            h.days_since_activity  = $days_since_activity,
            h.risk_factors     = $risk_factors,
            h.recommendation   = $recommendation,
            h.updated_at       = $updated_at
        WITH h
        MATCH (p:EntityInstance:ActionPlan {id: $plan_id})
        MERGE (p)-[:HAS_HEALTH]->(h)
        """,
        {
            "id": health_id,
            "plan_id": health["plan_id"],
            "user_id": health["user_id"],
            "score": health["score"],
            "status": health["status"],
            "total_tasks": health["total_tasks"],
            "done_tasks": health["done_tasks"],
            "in_progress_tasks": health["in_progress_tasks"],
            "completion_pct": health["completion_pct"],
            "days_remaining": health.get("days_remaining"),
            "projected_completion": health.get("projected_completion"),
            "days_since_activity": health["days_since_activity"],
            "risk_factors": json.dumps(health["risk_factors"], ensure_ascii=False),
            "recommendation": health["recommendation"],
            "updated_at": health["updated_at"],
        },
    )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _row_to_dict(h: dict) -> dict[str, Any]:
    return {
        "plan_id": h.get("plan_id", ""),
        "user_id": h.get("user_id", ""),
        "score": float(h.get("score") or 0),
        "status": h.get("status", "on_track"),
        "total_tasks": int(h.get("total_tasks") or 0),
        "done_tasks": int(h.get("done_tasks") or 0),
        "in_progress_tasks": int(h.get("in_progress_tasks") or 0),
        "completion_pct": float(h.get("completion_pct") or 0),
        "days_remaining": h.get("days_remaining"),
        "projected_completion": h.get("projected_completion"),
        "days_since_activity": int(h.get("days_since_activity") or 0),
        "risk_factors": json.loads(h.get("risk_factors") or "[]"),
        "recommendation": h.get("recommendation", ""),
        "updated_at": h.get("updated_at"),
    }


def _parse_ts(ts: str, fallback: datetime) -> datetime:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return fallback


def _days_since_activity(
    tasks: list[dict],
    created_at: datetime,
    now: datetime,
) -> int:
    last_updates = [
        _parse_ts(t["updated_at"], now)
        for t in tasks
        if t.get("updated_at")
    ]
    if last_updates:
        return max(0, (now - max(last_updates)).days)
    return max(0, (now - created_at).days)
