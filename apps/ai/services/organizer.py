"""Reflective organizer agent — two-phase intelligent workspace curator.

Architecture per reflection cycle:
  1. build_user_context(depth)    — gather context at appropriate depth
  2. _synthesize_world_model()    — LLM call 1: update persistent UserModel
  3. _synthesize_actions()        — LLM call 2: produce a unified `actions` list
  4. create_agent_actions()       — persist all actions to :AgentAction (status=pending)
  5. apply_silent_actions()       — auto-apply visibility=silent actions immediately

Three reflection depths (triggered by interactions.py):
  - lightweight : 8 events + 4h cooldown — quick housekeeping
  - medium      : significant event (plan.created, task.completed, book.completed)
  - deep        : once daily or manual triggerDeepReflection — full curation pass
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
from apps.ai.services.interactions import get_recent_interactions, get_hot_nodes

logger = logging.getLogger(__name__)

# ── System prompts ────────────────────────────────────────────────────────────

_WORLD_MODEL_SYSTEM = """You are maintaining a persistent, evolving mental model of a user of a personal knowledge management platform called Latzu.

Your task: analyze the user's recent activity, what they've written, what they've talked about with the AI, their active tasks, their knowledge graph — then update the mental model that persists across sessions.

Be deeply analytical. Be honest about behavior patterns, including ones that hurt their progress.
Be specific about what the user is actually working on and trying to achieve.
When updating the model, MERGE with the existing model — don't erase history, improve accuracy.

Return ONLY a JSON object with these exact keys:
- life_areas: array of {name, description, node_ids (array of str), strength (0-1), last_active (ISO8601)}
- current_focus: string — what they're most actively working on RIGHT NOW
- long_term_goals: array of strings — ultimate objectives extracted from notes/chats/tasks
- momentum_topics: array of strings — topics with growing engagement
- stale_areas: array of strings — once-active areas that have gone quiet
- blockers: array of strings — specific obstacles to stated goals
- behavior_patterns: array of strings — HOW the user works (habits, tendencies)
- knowledge_frontier: array of strings — topics at the boundary of what they know
- graph_health: one of "fragmented" | "growing" | "healthy" | "stale"
- key_observations: array of strings — 3-5 specific, actionable insights from this cycle"""

_WORLD_MODEL_PROMPT = """Current persisted model (update this, do not replace wholesale):
{existing_model}

Recent interactions (last {hours}h):
{interactions}

Active tasks with content:
{tasks}

Recent notes (text):
{notes}

Recent chat messages:
{chat_messages}

Hot knowledge nodes:
{hot_nodes}

Full graph analysis:
{graph_analysis}

Workspaces and pages:
{workspaces}

User memory summary:
{memory_summary}

Self-observation (past agent actions and outcomes):
{past_outcomes}

Analyze everything above and return the updated model JSON."""

_ACTIONS_SYSTEM = """You are an intelligent workspace organizer for a personal knowledge management system.

You have a deep understanding of this user from their world model. Your job:
produce a list of AgentAction items the agent will take. Each action has a
`visibility` field that decides where it surfaces in the user's UI.

VISIBILITY LEVELS:
- "silent"  — auto-applied graph mutation; user does not see this. Use for low-risk
              structural changes (tag, link, surface_connection, archive_stale, etc.).
- "ambient" — appears in the inbox + bell. Use for messages that don't need an
              immediate response (insight, reminder, nudge, celebration, redirect).
- "inline"  — appears as a question card inside the chat dock or a contextual chip
              on a page. Use when you need a user response (clarification questions,
              confirmation of medium-risk graph mutations).
- "urgent"  — toast immediately + push. Use sparingly for time-critical things.

ACTION TYPES — graph mutations (typically silent):
  tag_node, link_nodes, create_workspace, create_workspace_page,
  move_to_workspace, surface_connection, archive_stale, merge_nodes,
  create_synthesis_node, extract_concept, create_life_area,
  link_to_life_area, build_hierarchy, update_task_priority,
  update_task_due, deprecate_node

ACTION TYPES — user messages (typically ambient/inline/urgent):
  reminder, insight, warning, milestone, suggestion, nudge,
  celebration, redirect, clarification_question

GRAPH ACTION CONSTRAINTS:
- Only propose changes for node IDs that exist in the data provided
- Never invent content; only reorganize, tag, link, synthesize, or surface existing content
- Prefer visibility="silent" + risk="low" for routine structural work
- Mark deletions or heavy restructures as risk="medium" or "high" with visibility="inline"
  so the user confirms first.
- create_workspace_page: payload = {workspace_id, title, content (markdown summary), icon (emoji)}
- create_workspace: payload = {title, icon, description}

USER MESSAGE CONSTRAINTS:
- Be direct and personal. If they're procrastinating, name it.
- Pick deliver_at relative to the user's day:
  * "now"     — urgent / immediate
  * "morning" — next 8:00 AM
  * "evening" — next 8:00 PM
  * "weekly"  — next Sunday 9:00 PM
- Set requires_response=true and provide response_options (array of {value, label})
  when you need the user to pick something — for example, clarification_question.

Return ONLY a JSON object with:
- actions: array of AgentAction objects

AgentAction shape:
{
  "type": one of the types above,
  "title": string (max 60 chars; for silent actions only — for messages, leave ""),
  "description": string (one sentence, the benefit),
  "message": string (max 200 chars; for messages — leave "" for silent actions),
  "visibility": "silent" | "ambient" | "inline" | "urgent",
  "requires_response": boolean (only true for inline questions),
  "response_options": array of {value, label}  (only when requires_response=true),
  "risk": "low" | "medium" | "high",
  "deliver_at": "now" | "morning" | "evening" | "weekly",
  "context": string (internal reason, not shown to user),
  "related_node_ids": array of strings,
  "payload": object with action-specific parameters (for graph mutations)
}"""

_ACTIONS_PROMPT = """World model:
{world_model}

Key observations from this cycle:
{key_observations}

Available node IDs (use ONLY these in payloads):
{available_node_ids}

Available workspaces (id + title + existing page titles):
{available_workspaces}

Active tasks (with IDs):
{tasks}

Propose AgentActions now."""


# ── Entry point ───────────────────────────────────────────────────────────────

async def run_reflection_cycle(user_id: str, depth: str = "lightweight") -> None:
    """Entry point — called by interactions._maybe_trigger_reflection via asyncio.create_task."""
    logger.info("Starting %s reflection for user %s", depth, user_id)
    try:
        context = await build_user_context(user_id, depth=depth)
        world_model, observations = await _synthesize_world_model(user_id, context)

        if world_model:
            await _persist_user_model(user_id, world_model)

        result = await _synthesize_actions(user_id, world_model, observations, context)
        actions = result.get("actions", [])

        if actions:
            await create_agent_actions(user_id, actions)
            await apply_silent_actions(user_id)

        # Goal engine: clarification questions, progress updates, implicit detection
        asyncio.create_task(_run_goal_engine_cycle(user_id, depth))

        logger.info(
            "%s reflection done for user %s: %d actions",
            depth, user_id, len(actions),
        )
    except Exception as exc:
        logger.error("Reflection cycle failed for user %s: %s", user_id, exc, exc_info=True)


async def _run_goal_engine_cycle(user_id: str, depth: str) -> None:
    """Run all goal engine passes: clarification, progress, detection (deep only)."""
    from apps.ai.services.goal_engine import (
        run_clarification_cycle,
        detect_implicit_goals,
        update_goal_progress,
        track_signal_effectiveness,
        create_goal,
    )
    try:
        await run_clarification_cycle(user_id)
        await update_goal_progress(user_id)
        if depth == "deep":
            await track_signal_effectiveness(user_id)
            detected = await detect_implicit_goals(user_id)
            for g in detected[:2]:
                await create_goal(
                    user_id,
                    g["title"],
                    g.get("raw_statement", ""),
                    source=g.get("source", "behavior"),
                )
        logger.info("Goal engine cycle done for user %s (depth=%s)", user_id, depth)
    except Exception as exc:
        logger.warning("Goal engine cycle error for user %s: %s", user_id, exc)


# ── Context assembly ──────────────────────────────────────────────────────────

async def build_user_context(user_id: str, depth: str = "lightweight") -> dict[str, Any]:
    """Assemble context payload at the requested depth.

    Deep mode adds: full graph analysis, workspace pages, agent bus summaries,
    and self-observation from past intent outcomes.
    """
    interactions_task = asyncio.create_task(
        get_recent_interactions(user_id, limit=40 if depth == "lightweight" else 100, hours=48 if depth == "lightweight" else 168)
    )
    hot_nodes_task = asyncio.create_task(get_hot_nodes(user_id, limit=15 if depth == "lightweight" else 40))
    model_task = asyncio.create_task(get_or_create_user_model(user_id))

    workspaces_task = asyncio.create_task(_read_workspaces_with_pages(user_id))

    memory_task = asyncio.create_task(run_query(
        "MATCH (m:UserContext {user_id: $uid}) RETURN m.summary AS summary, m.interests AS interests, m.knowledge_gaps AS gaps LIMIT 1",
        {"uid": user_id},
    ))

    interactions, hot_nodes, user_model, workspaces, memory_rows = await asyncio.gather(
        interactions_task, hot_nodes_task, model_task, workspaces_task, memory_task
    )

    memory_row = memory_rows[0] if memory_rows else {}
    memory_summary = memory_row.get("summary") or ""

    context: dict[str, Any] = {
        "depth": depth,
        "interactions": interactions,
        "hot_nodes": hot_nodes,
        "workspaces": workspaces,
        "memory_summary": memory_summary,
        "user_model": user_model,
        "tasks": [],
        "notes": [],
        "chat_messages": [],
        "graph_analysis": {},
        "past_outcomes": [],
    }

    if depth in ("medium", "deep"):
        tasks_task = asyncio.create_task(_read_active_tasks(user_id))
        notes_task = asyncio.create_task(_read_notes_content(user_id, limit=30 if depth == "medium" else 60))
        chat_task = asyncio.create_task(_read_chat_messages(user_id, limit=50 if depth == "medium" else 200))

        tasks, notes, chat_messages = await asyncio.gather(tasks_task, notes_task, chat_task)
        context["tasks"] = tasks
        context["notes"] = notes
        context["chat_messages"] = chat_messages

    if depth == "deep":
        graph_task = asyncio.create_task(_read_full_graph_analysis(user_id))
        outcomes_task = asyncio.create_task(_read_past_intent_outcomes(user_id))

        graph_analysis, past_outcomes = await asyncio.gather(graph_task, outcomes_task)
        context["graph_analysis"] = graph_analysis
        context["past_outcomes"] = past_outcomes

    return context


async def _read_notes_content(user_id: str, limit: int = 30) -> list[dict[str, Any]]:
    """Read actual note text for the user (Flashcard nodes used as notes)."""
    rows = await run_query(
        """
        MATCH (d:Deck {user_id: $uid})-[:CONTAINS]->(f:Flashcard)
        WHERE f.archived IS NULL OR f.archived = false
        RETURN f.id AS id, f.front AS title, f.back AS content,
               f.labels AS labels, f.updated_at AS updated_at
        ORDER BY f.updated_at DESC
        LIMIT $limit
        """,
        {"uid": user_id, "limit": limit},
    )
    return rows


async def _read_chat_messages(user_id: str, limit: int = 100) -> list[dict[str, Any]]:
    """Read recent chat messages across all user sessions."""
    rows = await run_query(
        """
        MATCH (s:ChatSession {user_id: $uid})-[:HAS_MESSAGE]->(m:ChatMessage)
        WHERE m.role = 'user'
        RETURN m.content AS content, m.timestamp AS timestamp, s.session_id AS session_id
        ORDER BY m.timestamp DESC
        LIMIT $limit
        """,
        {"uid": user_id, "limit": limit},
    )
    return rows


async def _read_active_tasks(user_id: str) -> list[dict[str, Any]]:
    """Read active planning tasks with their content."""
    rows = await run_query(
        """
        MATCH (t:EntityInstance {entity_type: 'PlanningTask', user_id: $uid})
        WHERE t.status <> 'completed' OR t.status IS NULL
        RETURN t.id AS id, t.name AS name, t.properties AS properties,
               t.created_at AS created_at, t.updated_at AS updated_at
        ORDER BY t.updated_at DESC
        LIMIT 40
        """,
        {"uid": user_id},
    )
    result = []
    for r in rows:
        props = r.get("properties") or "{}"
        if isinstance(props, str):
            try:
                props = json.loads(props)
            except Exception:
                props = {}
        result.append({
            "id": r["id"],
            "name": r.get("name", ""),
            "status": props.get("status", "todo"),
            "due_date": props.get("due_date"),
            "priority": props.get("priority"),
            "content": props.get("content", ""),
        })
    return result


async def _read_workspaces_with_pages(user_id: str) -> list[dict[str, Any]]:
    """Read workspaces with their pages for richer context."""
    rows = await run_query(
        """
        MATCH (w:EntityInstance {entity_type: 'Workspace', user_id: $uid})
        OPTIONAL MATCH (w)-[:CONTAINS]->(p:EntityInstance {entity_type: 'Page'})
        RETURN w.id AS id, w.properties AS ws_props, w.heat_score AS heat_score,
               collect({id: p.id, props: p.properties}) AS pages
        ORDER BY w.heat_score DESC LIMIT 20
        """,
        {"uid": user_id},
    )
    result = []
    for r in rows:
        try:
            wp = json.loads(r["ws_props"]) if isinstance(r["ws_props"], str) else (r["ws_props"] or {})
        except Exception:
            wp = {}
        page_titles = []
        for pg in (r.get("pages") or []):
            if not pg or not pg.get("id"):
                continue
            try:
                pp = json.loads(pg["props"]) if isinstance(pg["props"], str) else (pg["props"] or {})
                page_titles.append(pp.get("title", "Untitled"))
            except Exception:
                pass
        result.append({
            "id": r.get("id", ""),
            "title": wp.get("title", ""),
            "icon": wp.get("icon", "📁"),
            "description": wp.get("description", ""),
            "heat_score": r.get("heat_score") or 0.0,
            "pages": page_titles,
        })
    return result


async def _read_full_graph_analysis(user_id: str) -> dict[str, Any]:
    """Full structural analysis of the user's knowledge graph.

    Returns a compressed summary for LLM consumption — avoids sending
    all node content but gives the model a complete picture of graph shape.
    """
    stats_task = asyncio.create_task(run_query(
        """
        MATCH (n:KnowledgeNode {user_id: $uid})
        WITH count(n) AS user_nodes
        OPTIONAL MATCH (n1:KnowledgeNode {user_id: $uid})-[r]->(n2:KnowledgeNode)
        RETURN user_nodes, count(r) AS user_rels
        """,
        {"uid": user_id},
    ))

    hubs_task = asyncio.create_task(run_query(
        """
        MATCH (n:KnowledgeNode {user_id: $uid})
        OPTIONAL MATCH (n)-[r]-()
        WITH n, count(r) AS degree
        WHERE degree > 0
        RETURN n.id AS id, n.name AS name, n.type AS type,
               degree, n.heat_score AS heat_score
        ORDER BY degree DESC LIMIT 12
        """,
        {"uid": user_id},
    ))

    orphans_task = asyncio.create_task(run_query(
        """
        MATCH (n:KnowledgeNode {user_id: $uid})
        WHERE NOT (n)-[]-()
        RETURN n.id AS id, n.name AS name, n.type AS type,
               n.created_at AS created_at
        ORDER BY n.created_at DESC LIMIT 15
        """,
        {"uid": user_id},
    ))

    type_dist_task = asyncio.create_task(run_query(
        """
        MATCH (n:KnowledgeNode {user_id: $uid})
        RETURN n.type AS type, count(n) AS count
        ORDER BY count DESC
        """,
        {"uid": user_id},
    ))

    stale_task = asyncio.create_task(run_query(
        """
        MATCH (n:KnowledgeNode {user_id: $uid})
        WHERE (n.heat_score < 0.05 OR n.heat_score IS NULL)
          AND n.deprecated IS NULL
        RETURN n.id AS id, n.name AS name, n.type AS type
        ORDER BY n.created_at ASC LIMIT 12
        """,
        {"uid": user_id},
    ))

    stats, hubs, orphans, type_dist, stale = await asyncio.gather(
        stats_task, hubs_task, orphans_task, type_dist_task, stale_task
    )

    return {
        "stats": stats[0] if stats else {"user_nodes": 0, "user_rels": 0},
        "hub_nodes": hubs,
        "orphan_nodes": orphans,
        "type_distribution": type_dist,
        "stale_nodes": stale,
    }


async def _read_past_intent_outcomes(user_id: str) -> list[dict[str, Any]]:
    """Read outcomes of past agent actions for self-observation.

    The agent learns from what was applied vs. dismissed vs. failed.
    """
    rows = await run_query(
        """
        MATCH (a:AgentAction {user_id: $uid})
        WHERE a.status IN ['applied', 'dismissed', 'failed', 'responded']
        RETURN a.type AS type, a.title AS title,
               a.status AS status, a.risk AS risk, a.updated_at AS updated_at
        ORDER BY a.updated_at DESC LIMIT 30
        """,
        {"uid": user_id},
    )
    return rows


# ── UserContext persistence (organizer-side fields) ──────────────────────────

async def get_or_create_user_model(user_id: str) -> dict[str, Any]:
    """Return the persisted UserContext (organizer slice). Backward-compat name
    kept so callers that say "user_model" still work; it now reads :UserContext."""
    rows = await run_query(
        "MATCH (m:UserContext {user_id: $uid}) RETURN m",
        {"uid": user_id},
    )
    if rows:
        m = rows[0]["m"]
        return {
            "life_areas": _parse_json_list(m.get("life_areas")),
            "current_focus": m.get("current_focus", ""),
            "long_term_goals": _parse_json_list(m.get("long_term_goals")),
            "momentum_topics": _parse_json_list(m.get("momentum_topics")),
            "stale_areas": _parse_json_list(m.get("stale_areas")),
            "blockers": _parse_json_list(m.get("blockers")),
            "behavior_patterns": _parse_json_list(m.get("behavior_patterns")),
            "knowledge_frontier": _parse_json_list(m.get("knowledge_frontier")),
            "brain_tree_layout": _parse_json_list(m.get("brain_tree_layout")),
            "graph_health": m.get("graph_health", "unknown"),
            "model_version": int(m.get("model_version") or 0),
            "last_deep_reflection": m.get("last_deep_reflection"),
            "updated_at": m.get("updated_at"),
        }

    now = datetime.now(UTC).isoformat()
    empty: dict[str, Any] = {
        "life_areas": [], "current_focus": "", "long_term_goals": [],
        "momentum_topics": [], "stale_areas": [], "blockers": [],
        "behavior_patterns": [], "knowledge_frontier": [],
        "brain_tree_layout": [],
        "graph_health": "unknown", "model_version": 0,
        "last_deep_reflection": None, "updated_at": now,
    }
    await run_write(
        """
        MERGE (m:UserContext {user_id: $uid})
        ON CREATE SET
          m.life_areas = '[]', m.current_focus = '',
          m.long_term_goals = '[]', m.momentum_topics = '[]',
          m.stale_areas = '[]', m.blockers = '[]',
          m.behavior_patterns = '[]', m.knowledge_frontier = '[]',
          m.brain_tree_layout = '[]',
          m.graph_health = 'unknown', m.model_version = 0,
          m.updated_at = $now
        """,
        {"uid": user_id, "now": now},
    )
    return empty


async def _persist_user_model(user_id: str, model: dict[str, Any]) -> None:
    """Write updated organizer-side fields to the UserContext node."""
    now = datetime.now(UTC).isoformat()
    current = await get_or_create_user_model(user_id)
    version = int(current.get("model_version") or 0) + 1

    await run_write(
        """
        MERGE (m:UserContext {user_id: $uid})
        SET m.life_areas         = $life_areas,
            m.current_focus      = $current_focus,
            m.long_term_goals    = $long_term_goals,
            m.momentum_topics    = $momentum_topics,
            m.stale_areas        = $stale_areas,
            m.blockers           = $blockers,
            m.behavior_patterns  = $behavior_patterns,
            m.knowledge_frontier = $knowledge_frontier,
            m.brain_tree_layout  = $brain_tree_layout,
            m.graph_health       = $graph_health,
            m.model_version      = $version,
            m.updated_at         = $now
        """,
        {
            "uid": user_id,
            "life_areas": json.dumps(model.get("life_areas", []), ensure_ascii=False),
            "current_focus": model.get("current_focus", ""),
            "long_term_goals": json.dumps(model.get("long_term_goals", []), ensure_ascii=False),
            "momentum_topics": json.dumps(model.get("momentum_topics", []), ensure_ascii=False),
            "stale_areas": json.dumps(model.get("stale_areas", []), ensure_ascii=False),
            "blockers": json.dumps(model.get("blockers", []), ensure_ascii=False),
            "behavior_patterns": json.dumps(model.get("behavior_patterns", []), ensure_ascii=False),
            "knowledge_frontier": json.dumps(model.get("knowledge_frontier", []), ensure_ascii=False),
            "brain_tree_layout": json.dumps(model.get("brain_tree_layout", []), ensure_ascii=False),
            "graph_health": model.get("graph_health", "unknown"),
            "version": version,
            "now": now,
        },
    )


# ── Two-phase LLM synthesis ───────────────────────────────────────────────────

async def _synthesize_world_model(
    user_id: str,
    context: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Phase 1 — update the persistent UserModel from new observations."""
    depth = context.get("depth", "lightweight")
    hours = 48 if depth == "lightweight" else 168

    prompt = _WORLD_MODEL_PROMPT.format(
        existing_model=json.dumps(context["user_model"], ensure_ascii=False, indent=2),
        hours=hours,
        interactions=json.dumps(context["interactions"][:30], ensure_ascii=False, indent=2),
        tasks=json.dumps(context["tasks"][:20], ensure_ascii=False, indent=2),
        notes=json.dumps(
            [{"title": n.get("title", ""), "content": (n.get("content") or "")[:400]} for n in context["notes"][:20]],
            ensure_ascii=False, indent=2,
        ),
        chat_messages=json.dumps(
            [{"content": m.get("content", "")[:300]} for m in context["chat_messages"][:30]],
            ensure_ascii=False, indent=2,
        ),
        hot_nodes=json.dumps(context["hot_nodes"][:20], ensure_ascii=False, indent=2),
        graph_analysis=json.dumps(context.get("graph_analysis", {}), ensure_ascii=False, indent=2),
        workspaces=json.dumps(context["workspaces"][:15], ensure_ascii=False, indent=2),
        memory_summary=context["memory_summary"] or "No summary available.",
        past_outcomes=json.dumps(context.get("past_outcomes", [])[:20], ensure_ascii=False, indent=2),
    )

    try:
        result = await generate_json(prompt, system_instruction=_WORLD_MODEL_SYSTEM, temperature=0.2, model_name=get_agent_model())
        if isinstance(result, dict):
            observations = result.pop("key_observations", [])
            return result, observations if isinstance(observations, list) else []
        return {}, []
    except Exception as exc:
        logger.error("World model synthesis failed for user %s: %s", user_id, exc)
        return {}, []


async def _synthesize_actions(
    user_id: str,
    world_model: dict[str, Any],
    observations: list[str],
    context: dict[str, Any],
) -> dict[str, Any]:
    """Phase 2 — produce a unified `actions` array from the world model."""
    hot_node_ids = [n.get("id", "") for n in context["hot_nodes"] if n.get("id")]

    workspaces_with_pages = [
        {
            "id": w.get("id", ""),
            "title": w.get("title") or w.get("name", ""),
            "icon": w.get("icon", "📁"),
            "existing_pages": w.get("pages", []),
        }
        for w in context["workspaces"] if w.get("id")
    ]

    graph_hub_ids = [n.get("id", "") for n in context.get("graph_analysis", {}).get("hub_nodes", []) if n.get("id")]
    graph_orphan_ids = [n.get("id", "") for n in context.get("graph_analysis", {}).get("orphan_nodes", []) if n.get("id")]
    graph_stale_ids = [n.get("id", "") for n in context.get("graph_analysis", {}).get("stale_nodes", []) if n.get("id")]
    all_node_ids = list(dict.fromkeys(hot_node_ids + graph_hub_ids + graph_orphan_ids + graph_stale_ids))

    prompt = _ACTIONS_PROMPT.format(
        world_model=json.dumps(world_model, ensure_ascii=False, indent=2),
        key_observations=json.dumps(observations, ensure_ascii=False, indent=2),
        available_node_ids=json.dumps(all_node_ids, ensure_ascii=False),
        available_workspaces=json.dumps(workspaces_with_pages, ensure_ascii=False, indent=2),
        tasks=json.dumps(context["tasks"][:15], ensure_ascii=False, indent=2),
    )

    try:
        result = await generate_json(prompt, system_instruction=_ACTIONS_SYSTEM, temperature=0.3, model_name=get_agent_model())
        if not isinstance(result, dict):
            return {"actions": []}

        actions = [a for a in (result.get("actions") or []) if _is_valid_action(a)]
        return {"actions": actions}
    except Exception as exc:
        logger.error("Action synthesis failed for user %s: %s", user_id, exc)
        return {"actions": []}


_GRAPH_ACTION_TYPES = {
    "tag_node", "link_nodes", "create_workspace", "create_workspace_page",
    "move_to_workspace", "surface_connection", "archive_stale", "merge_nodes",
    "create_synthesis_node", "extract_concept", "create_life_area",
    "link_to_life_area", "build_hierarchy", "update_task_priority",
    "update_task_due", "deprecate_node",
}
_MESSAGE_ACTION_TYPES = {
    "reminder", "insight", "warning", "milestone", "suggestion", "nudge",
    "celebration", "redirect", "clarification_question",
}


def _is_valid_action(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    t = item.get("type")
    if t not in _GRAPH_ACTION_TYPES and t not in _MESSAGE_ACTION_TYPES:
        return False
    if item.get("visibility") not in ("silent", "ambient", "inline", "urgent"):
        return False
    # Graph mutations must have a dict payload
    if t in _GRAPH_ACTION_TYPES and not isinstance(item.get("payload"), dict):
        return False
    # User messages must have either message or description
    if t in _MESSAGE_ACTION_TYPES:
        if not (item.get("message") or item.get("description")):
            return False
    return True


# ── AgentAction management (unified intent + signal) ─────────────────────────

def _compute_deliver_at(timing: str) -> str:
    """Convert delivery_timing to a concrete ISO8601 timestamp."""
    now = datetime.now(UTC)
    if timing == "now":
        return now.isoformat()
    if timing == "morning":
        target = now.replace(hour=13, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target.isoformat()
    if timing == "evening":
        target = now.replace(hour=1, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target.isoformat()
    if timing == "weekly":
        days_until_sunday = (6 - now.weekday()) % 7 or 7
        target = (now + timedelta(days=days_until_sunday)).replace(hour=2, minute=0, second=0, microsecond=0)
        return target.isoformat()
    return now.isoformat()


async def create_agent_actions(user_id: str, actions: list[dict[str, Any]]) -> list[str]:
    """Persist AgentAction nodes from the agent's output. Replaces the prior
    create_agent_intents + queue_focus_signals split."""
    from apps.ai.services.agent_actions import (
        WAITING_FOR_CONTENT_DELIVER_AT,
        _content_ready_for,
        compute_target_route,
    )

    now = datetime.now(UTC).isoformat()
    action_ids: list[str] = []

    for action in actions:
        action_id = str(uuid.uuid4())
        deliver_at = _compute_deliver_at(action.get("deliver_at", "now"))
        # Title fallback to message (for user-message actions)
        title = action.get("title") or (action.get("message") or "")[:60]
        description = action.get("description") or action.get("message") or ""
        payload = action.get("payload") or {}
        # If this is a user-message action, embed message into payload for delivery
        if action.get("message"):
            payload = {**payload, "message": action["message"], "context": action.get("context", "")}

        # Resolve the destination the user lands on when tapping the body of
        # this notification (independent of any per-button typed action).
        target_route = action.get("target_route") or compute_target_route(action["type"], payload)

        # Content gate: if this notification depends on prefetched content
        # (e.g. "Tu próxima lección está lista") and that content isn't ready
        # yet, park the action at the WAITING sentinel. The prefetcher bumps
        # it back to the real deliver_at as soon as the content lands.
        if not await _content_ready_for(payload):
            deliver_at = WAITING_FOR_CONTENT_DELIVER_AT

        await run_write(
            """
            CREATE (a:AgentAction {
              id: $id, user_id: $uid,
              type: $type, title: $title, description: $description,
              payload: $payload,
              visibility: $visibility,
              requires_response: $requires_response,
              response_options: $response_options,
              risk: $risk,
              status: 'pending',
              deliver_at: $deliver_at,
              target_route: $target_route,
              related_node_ids: $related_node_ids,
              created_at: $now, updated_at: $now
            })
            """,
            {
                "id": action_id, "uid": user_id,
                "type": action["type"],
                "title": title,
                "description": description,
                "payload": json.dumps(payload, ensure_ascii=False),
                "visibility": action.get("visibility", "ambient"),
                "requires_response": bool(action.get("requires_response", False)),
                "response_options": json.dumps(action.get("response_options") or []),
                "risk": action.get("risk", "low"),
                "deliver_at": deliver_at,
                "target_route": target_route,
                "related_node_ids": json.dumps(action.get("related_node_ids") or []),
                "now": now,
            },
        )
        action_ids.append(action_id)

    return action_ids


async def get_agent_actions(
    user_id: str,
    status: str | None = None,
    visibility: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return AgentAction nodes — replaces both get_agent_intents and get_focus_signals."""
    now = datetime.now(UTC).isoformat()
    where = ["a.user_id = $uid"]
    if status:
        where.append("a.status = $status")
    else:
        # Default: actions that still need the user's attention.
        #   - 'pending' actions whose deliver_at has passed
        #   - 'delivered' actions that require a response and haven't been answered
        #     (so cron-delivered events with Empezar/Snooze/Skip stay in the bell
        #      until the user actually clicks something)
        where.append("a.deliver_at <= $now")
        where.append(
            "(a.status = 'pending' OR "
            "(a.status = 'delivered' AND a.requires_response = true AND a.user_response IS NULL))"
        )
    if visibility:
        where.append("a.visibility = $visibility")
    where_clause = " AND ".join(where)

    rows = await run_query(
        f"""
        MATCH (a:AgentAction)
        WHERE {where_clause}
        RETURN a.id AS id, a.user_id AS user_id, a.type AS type,
               a.title AS title, a.description AS description,
               a.payload AS payload,
               a.visibility AS visibility,
               a.requires_response AS requires_response,
               a.response_options AS response_options,
               a.risk AS risk, a.status AS status,
               a.deliver_at AS deliver_at,
               a.target_route AS target_route,
               a.related_node_ids AS related_node_ids,
               a.user_response AS user_response,
               a.responded_at AS responded_at,
               a.was_effective AS was_effective,
               a.created_at AS created_at,
               a.updated_at AS updated_at
        ORDER BY a.deliver_at ASC, a.created_at DESC
        LIMIT $limit
        """,
        {"uid": user_id, "status": status or "", "now": now, "visibility": visibility or "", "limit": limit},
    )
    return rows


async def dismiss_action(action_id: str, user_id: str) -> bool:
    rows = await run_query(
        "MATCH (a:AgentAction {id: $id, user_id: $uid}) RETURN a.id AS id",
        {"id": action_id, "uid": user_id},
    )
    if not rows:
        return False
    now = datetime.now(UTC).isoformat()
    await run_write(
        "MATCH (a:AgentAction {id: $id}) SET a.status = 'dismissed', a.updated_at = $now",
        {"id": action_id, "now": now},
    )
    return True


async def apply_silent_actions(user_id: str) -> int:
    """Auto-apply all pending visibility=silent actions. Replaces apply_low_risk_intents."""
    rows = await run_query(
        """
        MATCH (a:AgentAction {user_id: $uid, status: 'pending', visibility: 'silent'})
        RETURN a.id AS id, a.type AS type, a.payload AS payload
        """,
        {"uid": user_id},
    )

    applied = 0
    for row in rows:
        try:
            payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
            success = await _execute_action(row["type"], payload, user_id)
            status = "applied" if success else "failed"
        except Exception as exc:
            logger.warning("Action %s execution error: %s", row["id"], exc)
            status = "failed"

        await _update_action_status(row["id"], status)
        if status == "applied":
            applied += 1

    return applied


async def apply_action(action_id: str, user_id: str) -> bool:
    """Manually apply a pending action (e.g. user confirmed a medium-risk graph mutation)."""
    rows = await run_query(
        "MATCH (a:AgentAction {id: $id, user_id: $uid}) RETURN a.type AS type, a.payload AS payload",
        {"id": action_id, "uid": user_id},
    )
    if not rows:
        return False
    try:
        payload = json.loads(rows[0]["payload"]) if isinstance(rows[0]["payload"], str) else rows[0]["payload"]
        success = await _execute_action(rows[0]["type"], payload, user_id)
    except Exception as exc:
        logger.warning("apply_action error: %s", exc)
        success = False
    await _update_action_status(action_id, "applied" if success else "failed")
    return success


# ── Intent executors ──────────────────────────────────────────────────────────

async def _execute_action(intent_type: str, payload: dict[str, Any], user_id: str = "") -> bool:
    now = datetime.now(UTC).isoformat()

    if intent_type == "tag_node":
        node_id = payload.get("node_id")
        tags = payload.get("tags", [])
        if not node_id or not tags:
            return False
        rows = await run_query("MATCH (n:KnowledgeNode {id: $id}) RETURN n.tags AS tags", {"id": node_id})
        if not rows:
            return False
        merged = list(dict.fromkeys(_parse_json_list(rows[0].get("tags")) + tags))
        await run_write(
            "MATCH (n:KnowledgeNode {id: $id}) SET n.tags = $tags, n.updated_at = $now",
            {"id": node_id, "tags": json.dumps(merged), "now": now},
        )
        return True

    if intent_type == "link_nodes":
        from_id = payload.get("from_id")
        to_id = payload.get("to_id")
        rel = (payload.get("relationship", "RELATED_TO") or "RELATED_TO").upper().replace(" ", "_")
        weight = float(payload.get("weight", 0.6))
        if not from_id or not to_id:
            return False
        await run_write(
            f"""
            MATCH (a:KnowledgeNode {{id: $from_id}})
            WITH a
            MATCH (b:KnowledgeNode {{id: $to_id}})
            MERGE (a)-[r:{rel}]->(b)
            ON CREATE SET r.weight = $weight, r.created_at = $now, r.source = 'organizer'
            ON MATCH  SET r.weight = $weight
            """,
            {"from_id": from_id, "to_id": to_id, "weight": weight, "now": now},
        )
        return True

    if intent_type == "move_to_workspace":
        node_id = payload.get("node_id")
        ws_id = payload.get("workspace_id")
        if not node_id or not ws_id:
            return False
        await run_write(
            """
            MATCH (n:KnowledgeNode {id: $nid}), (w:EntityInstance {id: $wid})
            MERGE (w)-[r:CONTAINS]->(n)
            ON CREATE SET r.created_at = $now, r.source = 'organizer'
            """,
            {"nid": node_id, "wid": ws_id, "now": now},
        )
        return True

    if intent_type == "merge_nodes":
        # Merge source into target: copy tags, redirect all edges, mark source deprecated
        source_id = payload.get("source_id")
        target_id = payload.get("target_id")
        if not source_id or not target_id:
            return False
        rows = await run_query(
            "MATCH (s:KnowledgeNode {id: $sid}) RETURN s.tags AS tags, s.content AS content",
            {"sid": source_id},
        )
        if not rows:
            return False
        source_tags = _parse_json_list(rows[0].get("tags"))
        target_rows = await run_query(
            "MATCH (t:KnowledgeNode {id: $tid}) RETURN t.tags AS tags", {"tid": target_id}
        )
        if not target_rows:
            return False
        merged_tags = list(dict.fromkeys(_parse_json_list(target_rows[0].get("tags")) + source_tags))
        await run_write(
            """
            MATCH (s:KnowledgeNode {id: $sid}), (t:KnowledgeNode {id: $tid})
            OPTIONAL MATCH (x)-[r_in]->(s) WHERE x <> t
            FOREACH (_ IN CASE WHEN x IS NOT NULL THEN [1] ELSE [] END |
              MERGE (x)-[:RELATED_TO]->(t)
            )
            OPTIONAL MATCH (s)-[r_out]->(y) WHERE y <> t
            FOREACH (_ IN CASE WHEN y IS NOT NULL THEN [1] ELSE [] END |
              MERGE (t)-[:RELATED_TO]->(y)
            )
            SET t.tags = $tags, t.updated_at = $now
            SET s.deprecated = true, s.merged_into = $tid, s.updated_at = $now
            """,
            {"sid": source_id, "tid": target_id, "tags": json.dumps(merged_tags), "now": now},
        )
        return True

    if intent_type == "create_synthesis_node":
        name = payload.get("name")
        content = payload.get("content")
        source_ids = payload.get("source_node_ids", [])
        tags = payload.get("tags", [])
        if not name or not content or not user_id:
            return False
        node_id = str(uuid.uuid4())
        await run_write(
            """
            CREATE (n:KnowledgeNode {
              id: $id, name: $name, type: 'concept',
              content: $content, source_ref: 'organizer:synthesis',
              user_id: $uid, visibility: 'private',
              tags: $tags, heat_score: 0.0,
              created_at: $now, updated_at: $now
            })
            """,
            {
                "id": node_id, "name": name, "content": content,
                "uid": user_id, "tags": json.dumps(tags), "now": now,
            },
        )
        for src_id in source_ids[:10]:
            await run_write(
                """
                MATCH (s:KnowledgeNode {id: $sid}), (n:KnowledgeNode {id: $nid})
                MERGE (n)-[:SYNTHESIZED_FROM]->(s)
                """,
                {"sid": src_id, "nid": node_id},
            )
        return True

    if intent_type == "create_life_area":
        name = payload.get("name")
        description = payload.get("description", "")
        node_ids = payload.get("node_ids", [])
        confidence = float(payload.get("confidence", 0.7))
        if not name or not user_id:
            return False
        area_id = str(uuid.uuid4())
        await run_write(
            """
            MERGE (a:LifeArea {user_id: $uid, name: $name})
            ON CREATE SET a.id = $id, a.description = $desc,
                          a.confidence = $conf, a.last_active = $now,
                          a.created_at = $now, a.updated_at = $now
            ON MATCH  SET a.description = $desc, a.confidence = $conf,
                          a.last_active = $now, a.updated_at = $now
            """,
            {"uid": user_id, "name": name, "id": area_id, "desc": description, "conf": confidence, "now": now},
        )
        for nid in node_ids[:20]:
            await run_write(
                """
                MATCH (a:LifeArea {user_id: $uid, name: $name}), (n:KnowledgeNode {id: $nid})
                MERGE (a)-[:CONTAINS]->(n)
                """,
                {"uid": user_id, "name": name, "nid": nid},
            )
        return True

    if intent_type == "link_to_life_area":
        area_name = payload.get("life_area_name")
        node_id = payload.get("node_id")
        if not area_name or not node_id or not user_id:
            return False
        await run_write(
            """
            MATCH (a:LifeArea {user_id: $uid, name: $name}), (n:KnowledgeNode {id: $nid})
            MERGE (a)-[:CONTAINS]->(n)
            """,
            {"uid": user_id, "name": area_name, "nid": node_id},
        )
        return True

    if intent_type == "build_hierarchy":
        parent_id = payload.get("parent_id")
        child_ids = payload.get("child_ids", [])
        if not parent_id or not child_ids:
            return False
        for child_id in child_ids[:10]:
            await run_write(
                """
                MATCH (p:KnowledgeNode {id: $pid}), (c:KnowledgeNode {id: $cid})
                MERGE (c)-[r:PART_OF]->(p)
                ON CREATE SET r.created_at = $now, r.source = 'organizer'
                """,
                {"pid": parent_id, "cid": child_id, "now": now},
            )
        return True

    if intent_type == "update_task_priority":
        task_id = payload.get("task_id")
        priority = payload.get("priority")
        if not task_id or not priority:
            return False
        rows = await run_query(
            "MATCH (t:EntityInstance {id: $id}) RETURN t.properties AS props", {"id": task_id}
        )
        if not rows:
            return False
        props = rows[0].get("props") or "{}"
        if isinstance(props, str):
            try:
                props = json.loads(props)
            except Exception:
                props = {}
        props["priority"] = priority
        await run_write(
            "MATCH (t:EntityInstance {id: $id}) SET t.properties = $props, t.updated_at = $now",
            {"id": task_id, "props": json.dumps(props), "now": now},
        )
        return True

    if intent_type == "update_task_due":
        task_id = payload.get("task_id")
        due_date = payload.get("due_date")
        if not task_id or not due_date:
            return False
        rows = await run_query(
            "MATCH (t:EntityInstance {id: $id}) RETURN t.properties AS props", {"id": task_id}
        )
        if not rows:
            return False
        props = rows[0].get("props") or "{}"
        if isinstance(props, str):
            try:
                props = json.loads(props)
            except Exception:
                props = {}
        props["due_date"] = due_date
        await run_write(
            "MATCH (t:EntityInstance {id: $id}) SET t.properties = $props, t.updated_at = $now",
            {"id": task_id, "props": json.dumps(props), "now": now},
        )
        return True

    if intent_type == "deprecate_node":
        node_id = payload.get("node_id")
        reason = payload.get("reason", "")
        if not node_id:
            return False
        await run_write(
            """
            MATCH (n:KnowledgeNode {id: $id})
            SET n.deprecated = true, n.deprecation_reason = $reason, n.updated_at = $now
            """,
            {"id": node_id, "reason": reason, "now": now},
        )
        return True

    if intent_type == "create_workspace_page":
        workspace_id = payload.get("workspace_id")
        title = payload.get("title")
        content = payload.get("content", "")
        icon = payload.get("icon", "📄")
        if not workspace_id or not title or not user_id:
            return False
        # Verify workspace belongs to user
        ws_rows = await run_query(
            "MATCH (w:EntityInstance {id: $wid, user_id: $uid}) RETURN w.id AS id",
            {"wid": workspace_id, "uid": user_id},
        )
        if not ws_rows:
            return False
        # Check if a page with same title already exists
        existing = await run_query(
            """
            MATCH (w:EntityInstance {id: $wid})-[:CONTAINS]->(p:EntityInstance {entity_type: 'Page'})
            RETURN p.properties AS props
            """,
            {"wid": workspace_id},
        )
        for ex in existing:
            try:
                ep = json.loads(ex["props"]) if isinstance(ex["props"], str) else (ex["props"] or {})
                if ep.get("title", "").lower() == title.lower():
                    return True  # Already exists, count as success
            except Exception:
                pass
        page_id = str(uuid.uuid4())
        props = json.dumps({"title": title, "content": content, "icon": icon, "userId": user_id})
        await run_write(
            """
            MATCH (ws:EntityInstance {id: $wid, user_id: $uid})
            CREATE (p:EntityInstance {
                id: $id, entity_type: 'Page', user_id: $uid,
                properties: $props, created_at: $now, updated_at: $now
            })
            CREATE (ws)-[:CONTAINS]->(p)
            """,
            {"wid": workspace_id, "uid": user_id, "id": page_id, "props": props, "now": now},
        )
        return True

    if intent_type == "create_workspace":
        title = payload.get("title")
        icon = payload.get("icon", "📁")
        description = payload.get("description", "")
        if not title or not user_id:
            return False
        ws_id = str(uuid.uuid4())
        props = json.dumps({"title": title, "icon": icon, "description": description, "userId": user_id})
        await run_write(
            """
            CREATE (w:EntityInstance {
                id: $id, entity_type: 'Workspace', user_id: $uid,
                properties: $props, created_at: $now, updated_at: $now,
                heat_score: 0.0
            })
            """,
            {"id": ws_id, "uid": user_id, "props": props, "now": now},
        )
        return True

    if intent_type in ("surface_connection", "extract_concept"):
        return True

    if intent_type == "archive_stale":
        node_id = payload.get("node_id")
        if not node_id:
            return False
        await run_write(
            "MATCH (n:KnowledgeNode {id: $id}) SET n.archived = true, n.updated_at = $now",
            {"id": node_id, "now": now},
        )
        return True

    logger.debug("Unhandled action type: %s", intent_type)
    return False


async def _update_action_status(action_id: str, status: str) -> None:
    now = datetime.now(UTC).isoformat()
    await run_write(
        "MATCH (a:AgentAction {id: $id}) SET a.status = $status, a.updated_at = $now",
        {"id": action_id, "status": status, "now": now},
    )


async def get_life_areas(user_id: str) -> list[dict[str, Any]]:
    rows = await run_query(
        """
        MATCH (a:LifeArea {user_id: $uid})
        OPTIONAL MATCH (a)-[:CONTAINS]->(n:KnowledgeNode)
        RETURN a.id AS id, a.name AS name, a.description AS description,
               a.confidence AS confidence, a.last_active AS last_active,
               a.created_at AS created_at, count(n) AS node_count
        ORDER BY a.confidence DESC
        """,
        {"uid": user_id},
    )
    return rows


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_json_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    try:
        return json.loads(value) if value else []
    except Exception:
        return []
