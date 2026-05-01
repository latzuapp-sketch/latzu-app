"""Inter-agent message bus backed by Neo4j.

Each sub-agent (books, planning, workspace) writes an AgentSummary node
after its analysis cycle. The master orchestrator reads all summaries before
phase 1 synthesis, enabling true cross-agent intelligence.

One AgentSummary per (agent_name, user_id) — always the latest.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from core.db import run_query, run_write

logger = logging.getLogger(__name__)


async def post_agent_summary(
    agent_name: str,
    user_id: str,
    insights: list[str],
    recommendations: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> None:
    """Write or overwrite this agent's latest summary for a user."""
    now = datetime.now(UTC).isoformat()
    await run_write(
        """
        MERGE (s:AgentSummary {agent_name: $agent, user_id: $uid})
        SET s.insights          = $insights,
            s.recommendations   = $recs,
            s.metadata          = $meta,
            s.updated_at        = $now
        """,
        {
            "agent": agent_name,
            "uid": user_id,
            "insights": json.dumps(insights, ensure_ascii=False),
            "recs": json.dumps(recommendations, ensure_ascii=False),
            "meta": json.dumps(metadata or {}, ensure_ascii=False),
            "now": now,
        },
    )


async def get_agent_summaries(
    user_id: str,
    max_age_hours: int = 48,
) -> dict[str, dict[str, Any]]:
    """Return {agent_name: {insights, recommendations, metadata}} for all recent summaries."""
    cutoff = (datetime.now(UTC) - timedelta(hours=max_age_hours)).isoformat()
    rows = await run_query(
        """
        MATCH (s:AgentSummary {user_id: $uid})
        WHERE s.updated_at >= $cutoff
        RETURN s.agent_name     AS agent,
               s.insights       AS insights,
               s.recommendations AS recs,
               s.metadata        AS meta,
               s.updated_at      AS updated_at
        """,
        {"uid": user_id, "cutoff": cutoff},
    )
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        agent = row.get("agent", "unknown")
        result[agent] = {
            "insights":        _parse_json_list(row.get("insights")),
            "recommendations": _parse_json_list(row.get("recs")),
            "metadata":        _parse_json_dict(row.get("meta")),
            "updated_at":      row.get("updated_at"),
        }
    return result


async def get_all_summaries_for_status(user_id: str) -> list[dict[str, Any]]:
    """Return all AgentSummary nodes for the user (for frontend status display)."""
    rows = await run_query(
        """
        MATCH (s:AgentSummary {user_id: $uid})
        RETURN s.agent_name AS agent_name, s.insights AS insights,
               s.recommendations AS recs, s.metadata AS meta,
               s.updated_at AS updated_at
        ORDER BY s.updated_at DESC
        """,
        {"uid": user_id},
    )
    out = []
    for row in rows:
        out.append({
            "agent_name":      row.get("agent_name", ""),
            "insights":        _parse_json_list(row.get("insights")),
            "recommendations": _parse_json_list(row.get("recs")),
            "metadata":        _parse_json_dict(row.get("meta")),
            "updated_at":      row.get("updated_at", ""),
        })
    return out


def _parse_json_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    try:
        return json.loads(value) if value else []
    except Exception:
        return []


def _parse_json_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value) if value else {}
    except Exception:
        return {}
