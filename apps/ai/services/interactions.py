"""Interaction tracking — records every user action and maintains heat scores.

Every meaningful user action (opening a book, completing a task, creating a note,
searching) is persisted as an InteractionEvent node. These events drive:

  1. Heat scores on KnowledgeNode / Workspace — surfaces "hot" content
  2. Reflection trigger — queues the organizer agent after N events
  3. Behavior pattern detection — raw material for the reflective agent

Two-layer design:
  - record_interaction()  →  <10ms, pure graph writes, no LLM
  - trigger_reflection()  →  async, enqueues run_reflection_cycle() if threshold met
"""

from __future__ import annotations

import json
import logging
import math
import uuid
from datetime import UTC, datetime
from typing import Any

from core.db import run_query, run_write

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────

# Heat score decay: half-life of ~7 hours (lambda = ln2 / 7h ≈ 0.099)
_HEAT_LAMBDA = 0.099

# Interaction weights (how much each event boosts heat)
EVENT_WEIGHTS: dict[str, float] = {
    "book.opened":          1.0,
    "book.chapter.read":    2.5,
    "book.completed":       4.0,
    "task.created":         2.0,
    "task.completed":       4.0,
    "task.updated":         1.0,
    "note.created":         2.5,
    "note.updated":         1.5,
    "search.query":         0.5,
    "workspace.visited":    0.5,
    "knowledge.viewed":     1.0,
    "knowledge.saved":      3.0,
    "plan.created":         3.0,
    "plan.milestone":       4.0,
    "chat.message":         1.5,
}

# Reflection is triggered when a user accumulates this many NEW events
REFLECTION_THRESHOLD = 8

# Minimum hours between reflection cycles for the same user
REFLECTION_COOLDOWN_HOURS = 4

# Events that immediately trigger a medium-depth reflection (regardless of threshold)
SIGNIFICANT_EVENTS = {
    "plan.created", "plan.milestone",
    "task.completed", "book.completed",
    "knowledge.saved",
}


# ── Heat score helper ─────────────────────────────────────────────────────────

def _decayed_heat(current: float, hours_elapsed: float, weight: float) -> float:
    """Apply exponential decay then add the new interaction weight."""
    return current * math.exp(-_HEAT_LAMBDA * hours_elapsed) + weight


# ── Core record function ──────────────────────────────────────────────────────

async def record_interaction(
    user_id: str,
    event_type: str,
    target_id: str | None = None,
    target_type: str | None = None,
    workspace_id: str | None = None,
    source: str = "user",
    duration_ms: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> str:
    """
    Persist one InteractionEvent and update heat scores.

    Returns the new event id.
    """
    event_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    weight = EVENT_WEIGHTS.get(event_type, 1.0)

    await run_write(
        """
        CREATE (e:InteractionEvent {
          id: $id,
          user_id: $user_id,
          event_type: $event_type,
          target_id: $target_id,
          target_type: $target_type,
          workspace_id: $workspace_id,
          source: $source,
          duration_ms: $duration_ms,
          metadata: $metadata,
          timestamp: $now
        })
        """,
        {
            "id": event_id,
            "user_id": user_id,
            "event_type": event_type,
            "target_id": target_id or "",
            "target_type": target_type or "",
            "workspace_id": workspace_id or "",
            "source": source,
            "duration_ms": duration_ms,
            "metadata": json.dumps(metadata or {}),
            "now": now,
        },
    )

    # Update heat score on the target KnowledgeNode (non-blocking best-effort)
    if target_id:
        try:
            await _update_node_heat(target_id, weight, now)
        except Exception as exc:
            logger.debug("Heat update skipped for %s: %s", target_id, exc)

    # Update workspace heat
    if workspace_id:
        try:
            await _update_workspace_heat(workspace_id, weight * 0.4, now)
        except Exception as exc:
            logger.debug("Workspace heat update skipped for %s: %s", workspace_id, exc)

    # Significant events fire a medium-depth reflection immediately (with cooldown)
    if event_type in SIGNIFICANT_EVENTS:
        import asyncio
        from apps.ai.services.organizer import run_reflection_cycle
        asyncio.create_task(run_reflection_cycle(user_id, depth="medium"))

        # Recompute plan health when a plan or its tasks change
        if event_type == "plan.created" and target_id:
            asyncio.create_task(_safe_compute_health(target_id))
        elif event_type in {"task.completed", "task.updated"} and target_id:
            asyncio.create_task(_trigger_plan_health_for_task(target_id))
    else:
        await _maybe_trigger_reflection(user_id)

    return event_id


async def _safe_compute_health(plan_id: str) -> None:
    try:
        from apps.ai.services.plan_health import compute_plan_health
        await compute_plan_health(plan_id)
    except Exception as exc:
        logger.debug("Plan health recompute failed for %s: %s", plan_id, exc)


async def _trigger_plan_health_for_task(task_id: str) -> None:
    """Read the task's planId, recompute plan health, and (Phase 2) maybe
    generate the next 3 adaptive tasks if the plan is running low.
    """
    try:
        rows = await run_query(
            "MATCH (t:EntityInstance:PlanningTask {id: $id}) "
            "RETURN t.properties AS props, t.user_id AS uid",
            {"id": task_id},
        )
        if not rows:
            return
        raw = rows[0].get("props") or "{}"
        props = json.loads(raw) if isinstance(raw, str) else raw
        plan_id = props.get("planId")
        user_id = rows[0].get("uid")
        if not plan_id:
            return

        await _safe_compute_health(plan_id)

        # Phase 2: when the user clears tasks, the mentor proactively queues
        # the next batch instead of leaving an empty plan. Only when the
        # task that fired this was actually completed (not just edited).
        if user_id and props.get("status") == "done":
            try:
                from apps.ai.services.goal_engine import maybe_generate_next_tasks
                import asyncio
                asyncio.create_task(maybe_generate_next_tasks(plan_id, user_id))
            except Exception as exc:
                logger.debug("maybe_generate_next_tasks dispatch failed: %s", exc)
    except Exception as exc:
        logger.debug("Plan health trigger failed for task %s: %s", task_id, exc)


async def _update_node_heat(node_id: str, weight: float, now: str) -> None:
    """Apply decayed heat to a KnowledgeNode."""
    rows = await run_query(
        "MATCH (n:KnowledgeNode {id: $id}) RETURN n.heat_score AS hs, n.heat_updated_at AS hu",
        {"id": node_id},
    )
    if not rows:
        return

    current = float(rows[0].get("hs") or 0.0)
    last_str = rows[0].get("hu") or now
    try:
        last_dt = datetime.fromisoformat(last_str)
        hours = (datetime.now(UTC) - last_dt).total_seconds() / 3600
    except Exception:
        hours = 0.0

    new_heat = _decayed_heat(current, hours, weight)
    await run_write(
        """
        MATCH (n:KnowledgeNode {id: $id})
        SET n.heat_score = $heat, n.heat_updated_at = $now
        """,
        {"id": node_id, "heat": round(new_heat, 4), "now": now},
    )


async def _update_workspace_heat(ws_id: str, weight: float, now: str) -> None:
    """Apply decayed heat to an EntityInstance:Workspace."""
    rows = await run_query(
        "MATCH (w:EntityInstance {id: $id}) RETURN w.heat_score AS hs, w.heat_updated_at AS hu",
        {"id": ws_id},
    )
    if not rows:
        return

    current = float(rows[0].get("hs") or 0.0)
    last_str = rows[0].get("hu") or now
    try:
        last_dt = datetime.fromisoformat(last_str)
        hours = (datetime.now(UTC) - last_dt).total_seconds() / 3600
    except Exception:
        hours = 0.0

    new_heat = _decayed_heat(current, hours, weight)
    await run_write(
        """
        MATCH (w:EntityInstance {id: $id})
        SET w.heat_score = $heat, w.heat_updated_at = $now
        """,
        {"id": ws_id, "heat": round(new_heat, 4), "now": now},
    )


# ── Reflection trigger ────────────────────────────────────────────────────────

async def _maybe_trigger_reflection(user_id: str) -> None:
    """Increment pending event counter; schedule reflection if threshold reached."""
    now = datetime.now(UTC).isoformat()

    # Upsert a counter node per user
    await run_write(
        """
        MERGE (c:ReflectionCounter {user_id: $uid})
        ON CREATE SET c.pending = 1, c.last_reflection = $epoch,
                      c.total_events = 1, c.updated_at = $now
        ON MATCH  SET c.pending = c.pending + 1,
                      c.total_events = c.total_events + 1,
                      c.updated_at = $now
        """,
        {"uid": user_id, "now": now, "epoch": "1970-01-01T00:00:00+00:00"},
    )

    rows = await run_query(
        "MATCH (c:ReflectionCounter {user_id: $uid}) RETURN c.pending AS p, c.last_reflection AS lr",
        {"uid": user_id},
    )
    if not rows:
        return

    pending = int(rows[0].get("p") or 0)
    last_str = rows[0].get("lr") or "1970-01-01T00:00:00+00:00"

    try:
        last_dt = datetime.fromisoformat(last_str)
        hours_since = (datetime.now(UTC) - last_dt).total_seconds() / 3600
    except Exception:
        hours_since = 999.0

    if pending >= REFLECTION_THRESHOLD and hours_since >= REFLECTION_COOLDOWN_HOURS:
        # Reset counter and fire async reflection
        await run_write(
            """
            MATCH (c:ReflectionCounter {user_id: $uid})
            SET c.pending = 0, c.last_reflection = $now
            """,
            {"uid": user_id, "now": now},
        )
        import asyncio
        from apps.ai.services.organizer import run_reflection_cycle
        asyncio.create_task(run_reflection_cycle(user_id))
        logger.info("Reflection cycle queued for user %s (%d events)", user_id, pending)


# ── Query helpers ─────────────────────────────────────────────────────────────

async def get_recent_interactions(
    user_id: str,
    limit: int = 50,
    hours: int = 48,
) -> list[dict[str, Any]]:
    """Return the N most recent interaction events for a user."""
    since = datetime.now(UTC).replace(
        microsecond=0
    ).isoformat().replace(
        "+00:00", "Z"
    )
    # Simple cutoff via string comparison (ISO8601 sorts lexicographically)
    from datetime import timedelta
    cutoff = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()

    rows = await run_query(
        """
        MATCH (e:InteractionEvent {user_id: $uid})
        WHERE e.timestamp >= $cutoff
        RETURN e.event_type AS event_type,
               e.target_id AS target_id,
               e.target_type AS target_type,
               e.workspace_id AS workspace_id,
               e.timestamp AS timestamp,
               e.metadata AS metadata
        ORDER BY e.timestamp DESC
        LIMIT $limit
        """,
        {"uid": user_id, "cutoff": cutoff, "limit": limit},
    )
    return rows


async def get_interaction_stats(user_id: str) -> dict[str, Any]:
    """Return aggregate interaction stats for the user."""
    rows = await run_query(
        """
        MATCH (e:InteractionEvent {user_id: $uid})
        RETURN count(e) AS total,
               count(DISTINCT e.target_id) AS unique_targets,
               collect(DISTINCT e.event_type) AS event_types
        """,
        {"uid": user_id},
    )
    counter_rows = await run_query(
        "MATCH (c:ReflectionCounter {user_id: $uid}) RETURN c.total_events AS te, c.last_reflection AS lr",
        {"uid": user_id},
    )
    row = rows[0] if rows else {}
    cr = counter_rows[0] if counter_rows else {}
    return {
        "total_events": int(row.get("total") or 0),
        "unique_targets": int(row.get("unique_targets") or 0),
        "event_types": list(row.get("event_types") or []),
        "last_reflection": cr.get("lr"),
    }


async def get_hot_nodes(user_id: str, limit: int = 10) -> list[dict[str, Any]]:
    """Return KnowledgeNodes with highest heat score for a user."""
    rows = await run_query(
        """
        MATCH (n:KnowledgeNode)
        WHERE n.heat_score IS NOT NULL AND n.heat_score > 0
          AND (n.visibility = 'public' OR n.user_id = $uid)
        RETURN n.id AS id, n.name AS name, n.type AS type,
               n.heat_score AS heat_score, n.source_ref AS source_ref
        ORDER BY n.heat_score DESC
        LIMIT $limit
        """,
        {"uid": user_id, "limit": limit},
    )
    return rows
