"""Daily Briefing — AI-generated personalized morning summary."""

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from apps.ai.services.llm import generate as llm_generate
from apps.ai.services.memory import get_user_context
from core.db import run_query

log = logging.getLogger(__name__)


async def get_today_tasks(user_id: str) -> list[dict]:
    now = datetime.now(UTC)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    today_end = now.replace(hour=23, minute=59, second=59).isoformat()

    rows = await run_query(
        """
        MATCH (e:EntityInstance {entityType: 'PlanningTask'})
        WHERE e.properties CONTAINS $user_id
        WITH e, apoc.convert.fromJsonMap(e.properties) AS props
        WHERE props.status <> 'done'
          AND props.dueDate IS NOT NULL
        RETURN props.title AS title, props.priority AS priority, props.dueDate AS due_date
        ORDER BY props.priority DESC
        LIMIT 10
        """,
        {"user_id": user_id},
    )
    return rows


async def get_due_notes_count(user_id: str) -> int:
    now = datetime.now(UTC).isoformat()
    rows = await run_query(
        """
        MATCH (d:Deck {user_id: $user_id})-[:CONTAINS]->(f:Flashcard)
        WHERE f.due_date <= $now
        RETURN count(f) AS total
        """,
        {"user_id": user_id, "now": now},
    )
    return int(rows[0]["total"]) if rows else 0


async def get_active_plans(user_id: str) -> list[dict]:
    rows = await run_query(
        """
        MATCH (e:EntityInstance {entityType: 'Plan'})
        WHERE e.properties CONTAINS $user_id
        WITH e, apoc.convert.fromJsonMap(e.properties) AS props
        WHERE props.status = 'active'
        RETURN props.title AS title, props.goal AS goal, props.progress AS progress
        LIMIT 3
        """,
        {"user_id": user_id},
    )
    return rows


async def get_serendipity_nodes(user_id: str, limit: int = 5) -> list[dict]:
    """Return random knowledge nodes from the user's library for rediscovery."""
    rows = await run_query(
        """
        MATCH (u:User {id: $user_id})-[:OWNS]->(n:KnowledgeNode)
        WITH n ORDER BY rand() LIMIT $limit
        RETURN n.id AS id, n.name AS name, n.type AS type,
               n.content AS content, n.source_ref AS source_ref
        """,
        {"user_id": user_id, "limit": limit},
    )
    if not rows:
        rows = await run_query(
            """
            MATCH (n:KnowledgeNode)
            WHERE NOT (n)-[:PRIVATE]->()
            WITH n ORDER BY rand() LIMIT $limit
            RETURN n.id AS id, n.name AS name, n.type AS type,
                   n.content AS content, n.source_ref AS source_ref
            """,
            {"limit": limit},
        )
    return rows


async def generate_daily_briefing(
    user_id: str,
    user_name: str = "Usuario",
) -> dict[str, Any]:
    """Generate a personalized AI briefing for the user's day."""

    memory, notes_due, plans = await _gather_all(user_id)

    hour = datetime.now().hour
    if hour < 12:
        greeting = "Buenos días"
    elif hour < 18:
        greeting = "Buenas tardes"
    else:
        greeting = "Buenas noches"

    # Build context for the AI
    context_parts = []
    if memory.get("summary"):
        context_parts.append(f"Perfil del usuario: {memory['summary']}")
    if memory.get("interests"):
        context_parts.append(f"Intereses principales: {', '.join(memory['interests'][:5])}")
    if memory.get("knowledge_gaps"):
        context_parts.append(f"Áreas de mejora: {', '.join(memory['knowledge_gaps'][:3])}")
    if memory.get("learning_style"):
        context_parts.append(f"Estilo de aprendizaje: {memory['learning_style']}")
    if plans:
        plan_strs = [f"'{p.get('title', '')}' (meta: {p.get('goal', '')})" for p in plans if p.get("title")]
        context_parts.append(f"Planes activos: {'; '.join(plan_strs)}")

    context_str = "\n".join(context_parts) if context_parts else "Usuario nuevo, sin historial previo."

    prompt = f"""{greeting}, {user_name}.

Contexto del usuario:
{context_str}

Notas pendientes de repasar hoy: {notes_due}
Sesiones de estudio completadas: {memory.get('session_count', 0)}

Genera un mensaje de briefing diario MUY personalizado para este usuario.
El mensaje debe:
1. Ser cálido y motivador pero directo (2-3 oraciones)
2. Referenciar específicamente sus intereses/planes actuales
3. Dar UNA sugerencia concreta para hoy basada en su perfil
4. Mencionar sus notas pendientes si hay más de 0
5. Sonar como un coach personal que conoce bien al usuario

Responde SOLO con un JSON con este formato exacto:
{{"headline": "frase corta impactante (max 60 chars)", "message": "mensaje personalizado (2-3 oraciones)", "suggestion": "sugerencia concreta de qué hacer hoy", "mood": "motivador|reflexivo|energético"}}"""

    try:
        raw = await llm_generate(prompt, temperature=0.7, max_tokens=400)
        raw = raw.strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1].lstrip("json").strip().rstrip("`").strip()
        result = json.loads(raw)
        return {
            "headline": result.get("headline", f"{greeting}, {user_name}"),
            "message": result.get("message", "Hoy es un gran día para aprender."),
            "suggestion": result.get("suggestion", "Repasa tus notas pendientes."),
            "mood": result.get("mood", "motivador"),
            "notes_due": notes_due,
            "active_plans": len(plans),
            "generated_at": datetime.now(UTC).isoformat(),
        }
    except Exception as exc:
        log.warning("Briefing generation failed: %s", exc)
        return {
            "headline": f"{greeting}, {user_name}",
            "message": "Listo para seguir aprendiendo. Revisa tus notas y tareas del día.",
            "suggestion": "Empieza con tus notas pendientes de repasar.",
            "mood": "motivador",
            "notes_due": notes_due,
            "active_plans": len(plans),
            "generated_at": datetime.now(UTC).isoformat(),
        }


async def quick_capture_and_route(
    user_id: str,
    text: str,
) -> dict[str, Any]:
    """
    AI classifies a quick capture and routes it to the right system.
    Returns: {type: note|task|reminder, saved: bool, summary: str, id: str|None}
    """
    prompt = f"""Classify this quick capture into ONE category and extract key info.

Text: "{text}"

Categories:
- "note": a fact, idea, concept, definition, or something to remember
- "task": something to DO (verb-driven: "call X", "buy Y", "finish Z")
- "reminder": a recurring or time-bound notification

Respond ONLY with JSON:
{{"type": "note|task|reminder", "title": "short title", "content": "cleaned up version of the text", "priority": "low|medium|high", "due_hint": "today|tomorrow|this_week|null"}}"""

    try:
        raw = await llm_generate(prompt, temperature=0.2, max_tokens=200)
        raw = raw.strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1].lstrip("json").strip().rstrip("`").strip()
        classified = json.loads(raw)
    except Exception:
        classified = {"type": "note", "title": text[:60], "content": text, "priority": "medium", "due_hint": "null"}

    capture_type = classified.get("type", "note")
    title = classified.get("title", text[:60])
    content = classified.get("content", text)

    if capture_type == "note":
        from apps.ai.services.extraction import extract_and_save
        from apps.ai.models.extraction import ExtractionRequest, ContentType
        try:
            result = await extract_and_save(
                ExtractionRequest(
                    text=f"{title}\n\n{content}",
                    source_ref="quick_capture",
                    user_id=user_id,
                    visibility="private",
                ),
            )
            return {
                "type": "note",
                "saved": True,
                "summary": f"Guardado como nota: '{title}'",
                "captured_id": None,
            }
        except Exception as exc:
            log.warning("Quick capture note failed: %s", exc)

    return {
        "type": capture_type,
        "saved": False,
        "summary": f"Capturado: '{title}' ({capture_type}). Procésalo en {capture_type == 'task' and '/planning' or '/notes'}.",
        "captured_id": None,
        "raw_title": title,
        "raw_content": content,
        "priority": classified.get("priority", "medium"),
        "due_hint": classified.get("due_hint", "null"),
    }


async def _gather_all(user_id: str):
    import asyncio
    results = await asyncio.gather(
        get_user_context(user_id),
        get_due_notes_count(user_id),
        get_active_plans(user_id),
        return_exceptions=True,
    )
    memory = results[0] if not isinstance(results[0], Exception) else {}
    notes_due = results[1] if not isinstance(results[1], Exception) else 0
    plans = results[2] if not isinstance(results[2], Exception) else []
    return memory, notes_due, plans
