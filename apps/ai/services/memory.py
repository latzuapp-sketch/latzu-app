"""User Context service — unified mental model of the user, stored in Neo4j.

Each user gets a single (:UserContext {user_id}) node holding both the
chat-side fields (summary, interests, knowledge_gaps, learning_style) and
the organizer-side fields (life_areas, current_focus, long_term_goals,
momentum_topics, stale_areas, blockers, behavior_patterns,
knowledge_frontier, graph_health, model_version, last_deep_reflection).

Replaces the prior split between :UserMemory (chat-side) and :UserModel
(organizer-side) which drifted out of sync.

The chat-side fields are updated by `update_user_context_from_session`
after every meaningful chat. The organizer-side fields are updated by
`organizer._persist_user_context` during reflection cycles.
"""

import json
import logging
from datetime import UTC, datetime
from typing import Any

from apps.ai.services.llm import generate, generate_json
from core.db import run_query, run_write

logger = logging.getLogger(__name__)

# ─── Default empty context ────────────────────────────────────────────────────

_EMPTY_CONTEXT: dict[str, Any] = {
    # Chat-side
    "summary": "",
    "interests": [],
    "knowledge_gaps": [],
    "learning_style": "",
    "session_count": 0,
    "message_count": 0,
    # Organizer-side
    "life_areas": [],
    "current_focus": "",
    "long_term_goals": [],
    "momentum_topics": [],
    "stale_areas": [],
    "blockers": [],
    "behavior_patterns": [],
    "knowledge_frontier": [],
    "graph_health": "unknown",
    "model_version": 0,
    "last_deep_reflection": None,
    "updated_at": None,
}

# ─── Memory update prompt ─────────────────────────────────────────────────────

_UPDATE_PROMPT = """You are building a learning profile for an AI assistant.
Based on a new conversation, update the user's learning profile.

EXISTING PROFILE:
{existing}

NEW CONVERSATION ({msg_count} messages):
{conversation}

USER PROFILE DATA:
- Profile type: {profile_type}
- Experience: {experience}
- Goals: {goals}
- Interests: {interests}

Return a JSON object with ONLY these fields:
{{
  "summary": "2-3 sentence description of what this user is learning and their progress",
  "interests": ["list", "of", "topic", "keywords", "max 12"],
  "knowledge_gaps": ["topics", "they", "need", "to", "learn", "max 6"],
  "learning_style": "brief description: e.g. 'hands-on, prefers code examples, asks follow-up questions'"
}}

Be specific and actionable. Merge the existing profile with new observations."""

# ─── Recommendation prompt ────────────────────────────────────────────────────

_CONTEXT_TEMPLATE = """USER LEARNING PROFILE:
- Summary: {summary}
- Current interests: {interests}
- Knowledge gaps to address: {gaps}
- Learning style: {style}

Adapt your response to their profile. If explaining a concept, relate it to their interests.
If they have knowledge gaps relevant to the question, proactively address them."""


# ─── Read context ────────────────────────────────────────────────────────────

async def get_user_context(user_id: str) -> dict[str, Any]:
    """Fetch the user's unified context node. Returns empty defaults if none exists."""
    rows = await run_query(
        """
        MATCH (m:UserContext {user_id: $uid})
        RETURN m
        """,
        {"uid": user_id},
    )
    if not rows:
        return _EMPTY_CONTEXT.copy()
    row = dict(rows[0]["m"])
    return {
        # Chat-side
        "summary": row.get("summary") or "",
        "interests": _parse_json_list(row.get("interests")),
        "knowledge_gaps": _parse_json_list(row.get("knowledge_gaps")),
        "learning_style": row.get("learning_style") or "",
        "session_count": row.get("session_count") or 0,
        "message_count": row.get("message_count") or 0,
        # Organizer-side
        "life_areas": _parse_json_value(row.get("life_areas"), []),
        "current_focus": row.get("current_focus") or "",
        "long_term_goals": _parse_json_list(row.get("long_term_goals")),
        "momentum_topics": _parse_json_list(row.get("momentum_topics")),
        "stale_areas": _parse_json_list(row.get("stale_areas")),
        "blockers": _parse_json_list(row.get("blockers")),
        "behavior_patterns": _parse_json_list(row.get("behavior_patterns")),
        "knowledge_frontier": _parse_json_list(row.get("knowledge_frontier")),
        "graph_health": row.get("graph_health") or "unknown",
        "model_version": int(row.get("model_version") or 0),
        "last_deep_reflection": row.get("last_deep_reflection"),
        "updated_at": row.get("updated_at"),
    }


def _parse_json_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return [str(v) for v in parsed] if isinstance(parsed, list) else []
        except (json.JSONDecodeError, TypeError):
            return []
    return []


def _parse_json_value(value: Any, default: Any) -> Any:
    """Parse any JSON value (list or dict) — falls back to default on error."""
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return default
    return value


# ─── Build context string for RAG injection ──────────────────────────────────

async def get_user_context_string(user_id: str) -> str:
    """Return a formatted context block to inject into the AI system prompt."""
    ctx = await get_user_context(user_id)
    if not ctx["summary"] and not ctx["interests"]:
        return ""

    interests_str = ", ".join(ctx["interests"][:8]) if ctx["interests"] else "not yet determined"
    gaps_str = ", ".join(ctx["knowledge_gaps"][:4]) if ctx["knowledge_gaps"] else "none identified"
    style_str = ctx["learning_style"] or "not yet determined"

    return _CONTEXT_TEMPLATE.format(
        summary=ctx["summary"] or "New user, no history yet.",
        interests=interests_str,
        gaps=gaps_str,
        style=style_str,
    )


# ─── Update memory after a session ───────────────────────────────────────────

async def update_user_context_from_session(
    user_id: str,
    session_messages: list[dict[str, str]],
    user_profile: dict[str, Any],
) -> None:
    """
    Run after a chat session completes. Calls Gemini to summarise what was learned
    and merges it into the UserContext node (chat-side fields only).

    user_profile should contain: profile_type, experience, goals, interests
    session_messages: list of {"role": "user"|"assistant", "content": "..."}
    """
    if not session_messages:
        return

    user_msgs = [m for m in session_messages if m.get("role") == "user"]
    if len(user_msgs) < 2:
        return  # Not enough signal — skip

    existing = await get_user_context(user_id)

    conversation = "\n".join(
        f"[{m['role'].upper()}]: {m['content'][:300]}"
        for m in session_messages[-30:]
    )

    # Only pass the chat-side slice to the prompt (organizer-side stays untouched here)
    chat_slice = {
        "summary": existing["summary"],
        "interests": existing["interests"],
        "knowledge_gaps": existing["knowledge_gaps"],
        "learning_style": existing["learning_style"],
    }

    prompt = _UPDATE_PROMPT.format(
        existing=json.dumps(chat_slice, ensure_ascii=False),
        conversation=conversation,
        msg_count=len(session_messages),
        profile_type=user_profile.get("profile_type", ""),
        experience=user_profile.get("experience", ""),
        goals=", ".join(user_profile.get("goals", [])),
        interests=", ".join(user_profile.get("interests", [])),
    )

    try:
        updated = await generate_json(prompt, temperature=0.2)
    except Exception as exc:
        logger.warning("Context update failed for user %s: %s", user_id, exc)
        return

    new_session_count = existing["session_count"] + 1
    new_message_count = existing["message_count"] + len(session_messages)
    now = datetime.now(UTC).isoformat()

    await run_write(
        """
        MERGE (m:UserContext {user_id: $uid})
        SET m.summary        = $summary,
            m.interests      = $interests,
            m.knowledge_gaps = $knowledge_gaps,
            m.learning_style = $learning_style,
            m.session_count  = $session_count,
            m.message_count  = $message_count,
            m.updated_at     = $now
        """,
        {
            "uid": user_id,
            "summary": updated.get("summary") or existing["summary"],
            "interests": json.dumps(updated.get("interests") or existing["interests"]),
            "knowledge_gaps": json.dumps(updated.get("knowledge_gaps") or existing["knowledge_gaps"]),
            "learning_style": updated.get("learning_style") or existing["learning_style"],
            "session_count": new_session_count,
            "message_count": new_message_count,
            "now": now,
        },
    )
    logger.info("Updated context for user %s (session #%d)", user_id, new_session_count)


# ─── Recommendations ──────────────────────────────────────────────────────────

async def get_recommendations(user_id: str, limit: int = 8) -> list[dict[str, Any]]:
    """
    Graph-traversal recommendations: find KnowledgeNodes related to what the user
    already owns but hasn't seen yet.

    Strategy:
      1. Traverse 1-2 hops from user's owned nodes
      2. Exclude already-owned nodes
      3. Boost nodes matching user's declared interests
      4. Rank by connection strength (how many owned nodes point to it)
    """
    # Step 1: Traverse from owned nodes
    traversal_rows = await run_query(
        """
        MATCH (u:User {id: $uid})-[:OWNS]->(owned:KnowledgeNode)
        MATCH (owned)-[:RELATED_TO|LEADS_TO|REQUIRES|IS_A|PART_OF|CONTAINS|EXPLAINS*1..2]
              ->(related:KnowledgeNode)
        WHERE NOT (u)-[:OWNS]->(related)
          AND NOT (u)-[:DISMISSED]->(related)
          AND related.id IS NOT NULL
        WITH related, count(DISTINCT owned) AS connection_strength
        ORDER BY connection_strength DESC
        LIMIT $limit
        RETURN related.id AS id, related.name AS name, related.type AS type,
               related.content AS content, related.source_ref AS source_ref,
               connection_strength,
               'graph_traversal' AS reason
        """,
        {"uid": user_id, "limit": limit},
    )

    results = list(traversal_rows)

    # Step 2: If not enough results, fill with interest-based recommendations
    if len(results) < limit:
        ctx = await get_user_context(user_id)
        interests = ctx.get("interests", [])[:5]
        gaps = ctx.get("knowledge_gaps", [])[:3]
        keywords = interests + gaps

        if keywords:
            existing_ids = {r["id"] for r in results}
            interest_rows = await run_query(
                """
                MATCH (n:KnowledgeNode)
                WHERE NOT (n)-[]-(:User {id: $uid})
                  AND NOT n.id IN $existing_ids
                  AND any(kw IN $keywords WHERE
                        toLower(n.name) CONTAINS toLower(kw) OR
                        toLower(n.content) CONTAINS toLower(kw))
                RETURN n.id AS id, n.name AS name, n.type AS type,
                       n.content AS content, n.source_ref AS source_ref,
                       1 AS connection_strength,
                       'interest_match' AS reason
                LIMIT $fill
                """,
                {
                    "uid": user_id,
                    "existing_ids": list(existing_ids),
                    "keywords": keywords,
                    "fill": limit - len(results),
                },
            )
            results.extend(interest_rows)

    return results


# ─── Record user interaction with a node ─────────────────────────────────────

async def record_node_interaction(
    user_id: str,
    node_id: str,
    interaction_type: str = "viewed",
) -> None:
    """
    Track that a user interacted with a KnowledgeNode.
    interaction_type: "viewed" | "saved" | "dismissed" | "shared"
    """
    now = datetime.now(UTC).isoformat()
    rel_type = interaction_type.upper()

    # For DISMISSED: create relationship to exclude from recommendations
    # For VIEWED: update count (upsert)
    if rel_type == "VIEWED":
        await run_write(
            f"""
            MATCH (u:User {{id: $uid}}), (n:KnowledgeNode {{id: $nid}})
            MERGE (u)-[r:VIEWED]->(n)
            ON CREATE SET r.count = 1, r.first_at = $now, r.last_at = $now
            ON MATCH  SET r.count = r.count + 1, r.last_at = $now
            """,
            {"uid": user_id, "nid": node_id, "now": now},
        )
    else:
        await run_write(
            f"""
            MATCH (u:User {{id: $uid}}), (n:KnowledgeNode {{id: $nid}})
            MERGE (u)-[r:{rel_type}]->(n)
            ON CREATE SET r.at = $now
            """,
            {"uid": user_id, "nid": node_id, "now": now},
        )
