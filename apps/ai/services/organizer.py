"""Reflective organizer agent — two-phase intelligent workspace curator.

Architecture per reflection cycle:
  1. build_user_context(depth)    — gather context at appropriate depth
  2. _synthesize_world_model()    — LLM call 1: update persistent UserModel
  3. _synthesize_actions()        — LLM call 2: produce graph intents + focus signals
  4. create_agent_intents()       — persist intents (status=pending)
  5. apply_low_risk_intents()     — auto-apply risk=low intents immediately
  6. queue_focus_signals()        — persist FocusSignal nodes for delivery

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
from apps.ai.services.agent_bus import get_agent_summaries, post_agent_summary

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

Books agent insights:
{books_insights}

Planning agent insights:
{planning_insights}

Self-observation (past agent actions and outcomes):
{past_outcomes}

Analyze everything above and return the updated model JSON."""

_ACTIONS_SYSTEM = """You are an intelligent workspace organizer for a personal knowledge management system.

You have a deep understanding of this user from their world model. Your job:
1. Take concrete actions to improve the structure of their knowledge graph
2. Queue focus signals — messages to send to the user at the right moment

GRAPH ACTIONS — be conservative and specific:
- Only propose changes for node IDs that exist in the data provided
- Never invent content; only reorganize, tag, link, synthesize, or surface existing content
- Prefer low-risk actions; mark anything that deletes or heavily restructures as medium/high risk
- create_workspace_page: payload = {workspace_id, title, content (markdown summary), icon (emoji)}
  Use this to scaffold useful pages inside existing workspaces based on what the user is studying.
  Only create if the workspace doesn't already have a similar page.
- create_workspace: payload = {title, icon, description} — only if a clear life area lacks a workspace

FOCUS SIGNALS — be direct and personal:
- The user values honesty. If they're procrastinating, name it. If they're doing well, acknowledge it.
- Choose delivery time wisely. Do not spam.
- delivery_timing options:
  * "now" — urgent, send immediately
  * "morning" — next 8:00 AM (schedule for tomorrow morning if it's past noon)
  * "evening" — next 8:00 PM
  * "weekly" — next Sunday 9:00 PM

Signal types: insight | reminder | action | nudge | celebration | redirect

Return ONLY a JSON object with:
- intents: array of AgentIntent objects
- focus_signals: array of FocusSignal objects

AgentIntent shape:
{
  "type": one of [tag_node, link_nodes, create_workspace, create_workspace_page,
                  move_to_workspace, surface_connection, archive_stale, merge_nodes,
                  create_synthesis_node, extract_concept, create_life_area,
                  link_to_life_area, build_hierarchy, update_task_priority,
                  update_task_due, deprecate_node],
  "title": string (max 60 chars),
  "description": string (one sentence, the benefit),
  "risk": "low" | "medium" | "high",
  "payload": object with action-specific parameters
}

FocusSignal shape:
{
  "message": string (direct, personal, max 200 chars),
  "type": "insight" | "reminder" | "action" | "nudge" | "celebration" | "redirect",
  "delivery_timing": "now" | "morning" | "evening" | "weekly",
  "context": string (internal reason, not shown to user),
  "related_node_ids": array of strings,
  "action_payload": object or null (optional action the user can trigger directly)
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

Books agent recommendations:
{books_recommendations}

Planning agent recommendations:
{planning_recommendations}

Propose graph actions and focus signals now."""


# ── Entry point ───────────────────────────────────────────────────────────────

async def run_reflection_cycle(user_id: str, depth: str = "lightweight") -> None:
    """Entry point — called by interactions._maybe_trigger_reflection via asyncio.create_task.

    For deep cycles: dispatch all sub-agents first so their insights feed the synthesis.
    """
    logger.info("Starting %s reflection for user %s", depth, user_id)
    try:
        # Deep cycles: run all sub-agents in parallel before synthesis
        if depth == "deep":
            await _dispatch_sub_agents(user_id)

        context = await build_user_context(user_id, depth=depth)
        world_model, observations = await _synthesize_world_model(user_id, context)

        if world_model:
            await _persist_user_model(user_id, world_model)

        result = await _synthesize_actions(user_id, world_model, observations, context)
        intents = result.get("intents", [])
        signals = result.get("focus_signals", [])

        if intents:
            await create_agent_intents(user_id, intents)
            await apply_low_risk_intents(user_id)

        if signals:
            await queue_focus_signals(user_id, signals)

        # Goal engine: clarification questions, progress updates, implicit detection
        asyncio.create_task(_run_goal_engine_cycle(user_id, depth))

        # Post organizer's own summary to the bus (self-observation for next cycle)
        if world_model:
            obs = observations[:5] if isinstance(observations, list) else []
            await post_agent_summary("organizer", user_id, obs, [], {
                "depth": depth,
                "intents_created": len(intents),
                "signals_queued": len(signals),
                "graph_health": world_model.get("graph_health", "unknown"),
            })

        logger.info(
            "%s reflection done for user %s: %d intents, %d signals",
            depth, user_id, len(intents), len(signals),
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


async def _dispatch_sub_agents(user_id: str) -> None:
    """Run all sub-agents in parallel and let them post to the agent bus."""
    from apps.ai.services.books_agent import run_books_cycle
    from apps.ai.services.planning_agent import run_planning_cycle

    try:
        await asyncio.gather(
            run_books_cycle(user_id),
            run_planning_cycle(user_id),
            return_exceptions=True,
        )
        logger.info("Sub-agents completed for user %s", user_id)
    except Exception as exc:
        logger.warning("Sub-agent dispatch error for user %s: %s", user_id, exc)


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
        "MATCH (m:UserMemory {user_id: $uid}) RETURN m.summary AS summary, m.interests AS interests, m.knowledge_gaps AS gaps LIMIT 1",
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
        "agent_summaries": {},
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
        bus_task = asyncio.create_task(get_agent_summaries(user_id, max_age_hours=48))
        outcomes_task = asyncio.create_task(_read_past_intent_outcomes(user_id))

        graph_analysis, agent_summaries, past_outcomes = await asyncio.gather(
            graph_task, bus_task, outcomes_task
        )
        context["graph_analysis"] = graph_analysis
        context["agent_summaries"] = agent_summaries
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
    """Read outcomes of past agent intents for self-observation.

    The agent learns from what was applied vs. dismissed vs. failed.
    """
    rows = await run_query(
        """
        MATCH (i:AgentIntent {user_id: $uid})
        WHERE i.status IN ['applied', 'dismissed', 'failed']
        RETURN i.type AS type, i.title AS title,
               i.status AS status, i.risk AS risk, i.updated_at AS updated_at
        ORDER BY i.updated_at DESC LIMIT 30
        """,
        {"uid": user_id},
    )
    return rows


# ── UserModel persistence ─────────────────────────────────────────────────────

async def get_or_create_user_model(user_id: str) -> dict[str, Any]:
    """Return the persisted UserModel, creating an empty one if it doesn't exist."""
    rows = await run_query(
        "MATCH (m:UserModel {user_id: $uid}) RETURN m",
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
        "graph_health": "unknown", "model_version": 0,
        "last_deep_reflection": None, "updated_at": now,
    }
    await run_write(
        """
        MERGE (m:UserModel {user_id: $uid})
        ON CREATE SET
          m.life_areas = '[]', m.current_focus = '',
          m.long_term_goals = '[]', m.momentum_topics = '[]',
          m.stale_areas = '[]', m.blockers = '[]',
          m.behavior_patterns = '[]', m.knowledge_frontier = '[]',
          m.graph_health = 'unknown', m.model_version = 0,
          m.updated_at = $now
        """,
        {"uid": user_id, "now": now},
    )
    return empty


async def _persist_user_model(user_id: str, model: dict[str, Any]) -> None:
    """Write updated UserModel back to Neo4j."""
    now = datetime.now(UTC).isoformat()
    current = await get_or_create_user_model(user_id)
    version = int(current.get("model_version") or 0) + 1

    await run_write(
        """
        MERGE (m:UserModel {user_id: $uid})
        SET m.life_areas        = $life_areas,
            m.current_focus     = $current_focus,
            m.long_term_goals   = $long_term_goals,
            m.momentum_topics   = $momentum_topics,
            m.stale_areas       = $stale_areas,
            m.blockers          = $blockers,
            m.behavior_patterns = $behavior_patterns,
            m.knowledge_frontier= $knowledge_frontier,
            m.graph_health      = $graph_health,
            m.model_version     = $version,
            m.updated_at        = $now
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

    agent_summaries = context.get("agent_summaries", {})
    books_data = agent_summaries.get("books", {})
    planning_data = agent_summaries.get("planning", {})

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
        books_insights=json.dumps(books_data.get("insights", []), ensure_ascii=False),
        planning_insights=json.dumps(planning_data.get("insights", []), ensure_ascii=False),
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
    """Phase 2 — produce graph intents and focus signals from the world model."""
    hot_node_ids = [n.get("id", "") for n in context["hot_nodes"] if n.get("id")]

    # Build rich workspace list with existing page titles for the LLM
    workspaces_with_pages = [
        {
            "id": w.get("id", ""),
            "title": w.get("title") or w.get("name", ""),
            "icon": w.get("icon", "📁"),
            "existing_pages": w.get("pages", []),
        }
        for w in context["workspaces"] if w.get("id")
    ]

    agent_summaries = context.get("agent_summaries", {})
    books_recs = agent_summaries.get("books", {}).get("recommendations", [])
    planning_recs = agent_summaries.get("planning", {}).get("recommendations", [])

    # Add graph analysis node IDs to available pool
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
        books_recommendations=json.dumps(books_recs[:5], ensure_ascii=False, indent=2),
        planning_recommendations=json.dumps(planning_recs[:5], ensure_ascii=False, indent=2),
    )

    try:
        result = await generate_json(prompt, system_instruction=_ACTIONS_SYSTEM, temperature=0.3, model_name=get_agent_model())
        if not isinstance(result, dict):
            return {"intents": [], "focus_signals": []}

        intents = [i for i in (result.get("intents") or []) if _is_valid_intent(i)]
        signals = [s for s in (result.get("focus_signals") or []) if _is_valid_signal(s)]
        return {"intents": intents, "focus_signals": signals}
    except Exception as exc:
        logger.error("Action synthesis failed for user %s: %s", user_id, exc)
        return {"intents": [], "focus_signals": []}


def _is_valid_intent(item: Any) -> bool:
    return (
        isinstance(item, dict)
        and isinstance(item.get("type"), str)
        and isinstance(item.get("title"), str)
        and item.get("risk") in ("low", "medium", "high")
        and isinstance(item.get("payload"), dict)
    )


def _is_valid_signal(item: Any) -> bool:
    return (
        isinstance(item, dict)
        and isinstance(item.get("message"), str)
        and item.get("type") in ("insight", "reminder", "action", "nudge", "celebration", "redirect")
        and item.get("delivery_timing") in ("now", "morning", "evening", "weekly")
    )


# ── FocusSignal management ────────────────────────────────────────────────────

def _compute_deliver_at(timing: str) -> str:
    """Convert delivery_timing to a concrete ISO8601 timestamp."""
    now = datetime.now(UTC)
    if timing == "now":
        return now.isoformat()
    if timing == "morning":
        # Next 8am UTC-5 = 13:00 UTC
        target = now.replace(hour=13, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target.isoformat()
    if timing == "evening":
        # Next 8pm UTC-5 = 01:00 UTC next day
        target = now.replace(hour=1, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target.isoformat()
    if timing == "weekly":
        days_until_sunday = (6 - now.weekday()) % 7 or 7
        target = (now + timedelta(days=days_until_sunday)).replace(hour=2, minute=0, second=0, microsecond=0)
        return target.isoformat()
    return now.isoformat()


async def queue_focus_signals(user_id: str, signals: list[dict[str, Any]]) -> list[str]:
    """Persist FocusSignal nodes from the agent's output."""
    now = datetime.now(UTC).isoformat()
    signal_ids: list[str] = []

    for sig in signals:
        signal_id = str(uuid.uuid4())
        deliver_at = _compute_deliver_at(sig.get("delivery_timing", "now"))

        action_payload = sig.get("action_payload") or {}
        # Extract response_options as a top-level field for fast frontend access
        response_options = action_payload.get("options", []) if isinstance(action_payload, dict) else []

        await run_write(
            """
            CREATE (f:FocusSignal {
              id: $id,
              user_id: $uid,
              message: $message,
              type: $type,
              deliver_at: $deliver_at,
              context: $context,
              related_node_ids: $related_node_ids,
              action_payload: $action_payload,
              response_options: $response_options,
              status: 'pending',
              created_at: $now
            })
            """,
            {
                "id": signal_id,
                "uid": user_id,
                "message": sig["message"],
                "type": sig["type"],
                "deliver_at": deliver_at,
                "context": sig.get("context", ""),
                "related_node_ids": json.dumps(sig.get("related_node_ids") or []),
                "action_payload": json.dumps(action_payload),
                "response_options": json.dumps(response_options),
                "now": now,
            },
        )
        signal_ids.append(signal_id)

    return signal_ids


async def get_focus_signals(
    user_id: str,
    status: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return FocusSignal nodes ready for delivery (deliver_at <= now by default)."""
    now = datetime.now(UTC).isoformat()
    where = "WHERE f.user_id = $uid"
    if status:
        where += " AND f.status = $status"
    else:
        where += " AND f.status = 'pending' AND f.deliver_at <= $now"

    rows = await run_query(
        f"""
        MATCH (f:FocusSignal)
        {where}
        RETURN f.id AS id, f.message AS message, f.type AS type,
               f.deliver_at AS deliver_at, f.context AS context,
               f.related_node_ids AS related_node_ids,
               f.action_payload AS action_payload,
               f.status AS status, f.created_at AS created_at,
               f.response_options AS response_options,
               f.was_effective AS was_effective,
               f.user_response AS user_response,
               f.responded_at AS responded_at
        ORDER BY f.deliver_at ASC
        LIMIT $limit
        """,
        {"uid": user_id, "status": status or "", "now": now, "limit": limit},
    )
    return rows


async def dismiss_focus_signal(signal_id: str, user_id: str) -> bool:
    rows = await run_query(
        "MATCH (f:FocusSignal {id: $id, user_id: $uid}) RETURN f.id AS id",
        {"id": signal_id, "uid": user_id},
    )
    if not rows:
        return False
    now = datetime.now(UTC).isoformat()
    await run_write(
        "MATCH (f:FocusSignal {id: $id}) SET f.status = 'dismissed', f.updated_at = $now",
        {"id": signal_id, "now": now},
    )
    return True


# ── AgentIntent persistence ───────────────────────────────────────────────────

async def create_agent_intents(user_id: str, intents: list[dict[str, Any]]) -> list[str]:
    now = datetime.now(UTC).isoformat()
    intent_ids: list[str] = []

    for intent in intents:
        intent_id = str(uuid.uuid4())
        await run_write(
            """
            CREATE (i:AgentIntent {
              id: $id, user_id: $uid,
              type: $type, title: $title,
              description: $description, risk: $risk,
              payload: $payload, status: 'pending',
              created_at: $now, updated_at: $now
            })
            """,
            {
                "id": intent_id, "uid": user_id,
                "type": intent["type"], "title": intent["title"],
                "description": intent.get("description", ""),
                "risk": intent["risk"],
                "payload": json.dumps(intent.get("payload", {})),
                "now": now,
            },
        )
        intent_ids.append(intent_id)

    return intent_ids


async def apply_low_risk_intents(user_id: str) -> int:
    rows = await run_query(
        """
        MATCH (i:AgentIntent {user_id: $uid, status: 'pending', risk: 'low'})
        RETURN i.id AS id, i.type AS type, i.payload AS payload
        """,
        {"uid": user_id},
    )

    applied = 0
    for row in rows:
        try:
            payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
            success = await _execute_intent(row["type"], payload, user_id)
            status = "applied" if success else "failed"
        except Exception as exc:
            logger.warning("Intent %s execution error: %s", row["id"], exc)
            status = "failed"

        await _update_intent_status(row["id"], status)
        if status == "applied":
            applied += 1

    return applied


# ── Intent executors ──────────────────────────────────────────────────────────

async def _execute_intent(intent_type: str, payload: dict[str, Any], user_id: str = "") -> bool:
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

    if intent_type == "queue_focus_signal":
        if not user_id:
            return False
        message = payload.get("message", "")
        if not message:
            return False
        signal = {
            "message": message,
            "type": payload.get("type", "insight"),
            "delivery_timing": payload.get("delivery_timing", "morning"),
            "context": payload.get("context", ""),
            "related_node_ids": payload.get("related_node_ids", []),
            "action_payload": payload.get("action_payload"),
        }
        await queue_focus_signals(user_id, [signal])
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

    logger.debug("Unhandled intent type: %s", intent_type)
    return False


async def _update_intent_status(intent_id: str, status: str) -> None:
    now = datetime.now(UTC).isoformat()
    await run_write(
        "MATCH (i:AgentIntent {id: $id}) SET i.status = $status, i.updated_at = $now",
        {"id": intent_id, "status": status, "now": now},
    )


# ── Public query helpers ──────────────────────────────────────────────────────

async def get_agent_intents(
    user_id: str,
    status: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    where = "WHERE i.user_id = $uid"
    if status:
        where += " AND i.status = $status"
    rows = await run_query(
        f"""
        MATCH (i:AgentIntent)
        {where}
        RETURN i.id AS id, i.type AS type, i.title AS title,
               i.description AS description, i.risk AS risk,
               i.status AS status, i.payload AS payload,
               i.created_at AS created_at
        ORDER BY i.created_at DESC
        LIMIT $limit
        """,
        {"uid": user_id, "status": status or "", "limit": limit},
    )
    return rows


async def approve_intent(intent_id: str, user_id: str) -> bool:
    rows = await run_query(
        "MATCH (i:AgentIntent {id: $id, user_id: $uid}) RETURN i.type AS type, i.payload AS payload",
        {"id": intent_id, "uid": user_id},
    )
    if not rows:
        return False
    payload = rows[0].get("payload", "{}")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            payload = {}
    success = await _execute_intent(rows[0]["type"], payload, user_id)
    await _update_intent_status(intent_id, "applied" if success else "failed")
    return success


async def dismiss_intent(intent_id: str, user_id: str) -> bool:
    rows = await run_query(
        "MATCH (i:AgentIntent {id: $id, user_id: $uid}) RETURN i.id AS id",
        {"id": intent_id, "uid": user_id},
    )
    if not rows:
        return False
    await _update_intent_status(intent_id, "dismissed")
    return True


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
