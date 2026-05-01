"""Books intelligence sub-agent.

Analyzes the user's library reading patterns and cross-references them with
their stated goals to produce:
  - Reading gap analysis (topics studied with no book coverage)
  - Next-read recommendations aligned to goals
  - Connections between books they've engaged with

Posts results to the agent bus for the master orchestrator to consume.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from core.db import run_query
from apps.ai.services.llm import generate_json, get_agent_model
from apps.ai.services.agent_bus import post_agent_summary

logger = logging.getLogger(__name__)

_BOOKS_SYSTEM = """\
You are a books intelligence agent for Latzu, a personal knowledge platform.

Analyze reading activity, knowledge nodes from books, and the user's goals.
Produce specific, actionable insights — not generic advice.

Return ONLY a valid JSON object with these exact keys:
- insights: array of strings — specific observations about reading patterns (max 5)
- recommendations: array of {book_id, title, reason, urgency: "high"|"medium"|"low"}
  ONLY recommend books from the provided library list. Match goals, not just interests.
- reading_gaps: array of strings — topics the user studies but has no book covering
- reading_strength: string — one sentence on what they read well
- cross_connections: array of strings — interesting links between books they've read and their tasks/goals
"""


async def run_books_cycle(user_id: str) -> dict[str, Any]:
    """Run the books intelligence cycle and post results to agent bus."""
    try:
        reading_events, book_nodes, library_books, user_model_data = await _gather_context(user_id)

        prompt = f"""User's book reading activity (recent):
{json.dumps(reading_events[:30], ensure_ascii=False, indent=2)}

Knowledge nodes the user owns from books (curated content they've engaged):
{json.dumps(book_nodes[:20], ensure_ascii=False, indent=2)}

Available library (all books):
{json.dumps([{"id": b.get("id"), "title": b.get("name"), "book_id": b.get("book_id"), "category": b.get("category"), "tags": _parse_tags(b.get("tags"))} for b in library_books[:60]], ensure_ascii=False, indent=2)}

User's world model:
Goals: {json.dumps(user_model_data.get("long_term_goals", []))}
Current focus: {user_model_data.get("current_focus", "unknown")}
Momentum topics: {json.dumps(user_model_data.get("momentum_topics", []))}
Knowledge frontier: {json.dumps(user_model_data.get("knowledge_frontier", []))}

Analyze and generate insights."""

        result = await generate_json(prompt, system_instruction=_BOOKS_SYSTEM, temperature=0.3, model_name=get_agent_model())
        if not isinstance(result, dict):
            result = {}

        insights = result.get("insights") or []
        recommendations = result.get("recommendations") or []
        metadata = {
            "reading_gaps": result.get("reading_gaps") or [],
            "reading_strength": result.get("reading_strength") or "",
            "cross_connections": result.get("cross_connections") or [],
            "books_engaged_count": len(reading_events),
        }

        await post_agent_summary("books", user_id, insights, recommendations, metadata)
        logger.info("Books agent done for user %s: %d insights", user_id, len(insights))
        return {"insights": insights, "recommendations": recommendations, "metadata": metadata}

    except Exception as exc:
        logger.error("Books agent failed for user %s: %s", user_id, exc)
        return {"insights": [], "recommendations": [], "metadata": {}}


async def _gather_context(user_id: str) -> tuple:
    from apps.ai.services.organizer import get_or_create_user_model

    reading_events_task = asyncio.create_task(run_query(
        """
        MATCH (e:InteractionEvent {user_id: $uid})
        WHERE e.event_type IN ['book.opened', 'book.chapter.read', 'book.completed', 'knowledge.viewed']
        RETURN e.event_type AS event_type, e.target_id AS target_id,
               e.timestamp AS timestamp
        ORDER BY e.timestamp DESC LIMIT 50
        """,
        {"uid": user_id},
    ))

    book_nodes_task = asyncio.create_task(run_query(
        """
        MATCH (n:KnowledgeNode)
        WHERE n.user_id = $uid AND n.source_ref STARTS WITH 'curated:'
        RETURN n.id AS id, n.name AS name, n.type AS type,
               n.heat_score AS heat_score, n.source_ref AS source_ref
        ORDER BY n.heat_score DESC LIMIT 30
        """,
        {"uid": user_id},
    ))

    library_task = asyncio.create_task(run_query(
        """
        MATCH (n:KnowledgeNode)
        WHERE n.source_ref STARTS WITH 'curated:' AND n.type = 'book'
        RETURN n.id AS id, n.name AS name, n.book_id AS book_id,
               n.category AS category, n.tags AS tags
        LIMIT 78
        """,
        {},
    ))

    model_task = asyncio.create_task(get_or_create_user_model(user_id))

    return await asyncio.gather(reading_events_task, book_nodes_task, library_task, model_task)


def _parse_tags(value: Any) -> list:
    if isinstance(value, list):
        return value
    try:
        return json.loads(value) if value else []
    except Exception:
        return []
