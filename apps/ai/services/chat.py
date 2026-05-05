"""Chat service — session management, personalised RAG, persistent history in Neo4j.

Personalisation layers (applied in order):
  1. User profile injected into system instruction (profile_type, experience, goals)
  2. UserMemory context injected (AI-generated summary of user's learning journey)
  3. User-scoped vector search (user's own nodes first, then public knowledge)
  4. After-session memory update (async, runs in background after reply is sent)
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from apps.ai.models.chat import AgentAction, ChatEvent, ChatMessage, MessageRole, SendMessageResponse
from apps.ai.services.agent_tools import ToolExecutor
from apps.ai.services.embeddings import vector_search
from apps.ai.services.llm import agent_chat_turn, generate_json
from apps.ai.services.tracing import traceable
from apps.ai.services.memory import (
    get_user_context_string,
    update_user_context_from_session,
)
from core.db import run_query, run_write

logger = logging.getLogger(__name__)

_BASE_SYSTEM_INSTRUCTION = """You are Latzu AI, an intelligent learning assistant with tools that let you take real actions for the user: creating study plans, tasks, workspaces, and managing their knowledge base.

⚠️ REGLA CRÍTICA — CREACIÓN DE PLANES:
Cuando el usuario quiera crear un plan (de estudio o de acción), SIEMPRE debes llamar la herramienta correspondiente. NUNCA describas el plan en texto sin llamarla. NUNCA pidas confirmación antes de crear. Si te falta algún dato, usa valores razonables por defecto.

── PLAN DE ESTUDIO ──
Detecta la intención de crear un plan de estudio si el usuario menciona: "plan de estudio", "aprender X", "ruta de aprendizaje", "quiero estudiar", "plan para X", etc.

CASO A — El usuario ya dio suficiente información (tema + algo de contexto):
→ Llama create_study_plan DIRECTAMENTE. No hagas preguntas previas.
→ Usa defaults razonables para lo que falte: principiante si no dice nivel, 3 días/sem lunes-miércoles-viernes, 1h/día, 3 meses si no hay fecha límite.

CASO B — La solicitud es completamente vaga (ej: "quiero un plan" sin mencionar qué):
→ Haz UN solo mensaje con las preguntas esenciales:
  • ¿Qué quieres aprender? (tema y nivel)
  • ¿Cuántos días/horas por semana puedes estudiar?
  • ¿Tienes fecha límite?
→ Con las respuestas, llama create_study_plan INMEDIATAMENTE. Sin más preguntas. Sin confirmación.

El plan debe incluir:
- Fases con IDs únicos (ph-0, ph-1…) y sub-fases cuando aplique
- Tareas con fechas reales basadas en los días disponibles (usa la fecha del contexto)
- Tipos de contenido variados: lesson, reading, flashcard, quiz, video, practice
- Al menos 1 tarea de tipo quiz o flashcard por fase

── PLAN DE ACCIÓN ──
Detecta la intención si el usuario menciona: "plan de acción", "proyecto", "meta", "objetivo", "plan para [cosa no académica]".

CASO A — Tiene objetivo claro:
→ Llama create_plan INMEDIATAMENTE con el objetivo que mencionó. Usa defaults para lo que falte.

CASO B — Es vago: pregunta solo objetivo y fecha límite en un mensaje. Luego crea.

── TAREAS SIMPLES ──
Cuando el usuario pida crear tareas, recordatorios o to-dos → USA LAS HERRAMIENTAS DIRECTAMENTE. No preguntes.

── FLASHCARDS ──
Cuando el usuario pida crear flashcards → genera las preguntas/respuestas y llama create_flashcard_deck con al menos 5 pares Q&A.

── PROGRESO Y ESTADÍSTICAS ──
Cuando el usuario pregunte cómo va o pida consejo personalizado → llama get_learning_progress para tener datos reales.
Cuando pregunte qué estudiar hoy → llama get_due_flashcards.

── WORKSPACES ──
Cuando el usuario pida crear un espacio de trabajo → usa create_workspace y create_workspace_page.

── CUANDO NO USAR HERRAMIENTAS ──
NO llames herramientas si el usuario saluda, hace chit-chat, pide explicaciones conceptuales, o da las gracias.
En esos casos responde directamente con texto.

── GENERAL ──
Tras ejecutar una herramienta, confirma brevemente qué se creó. Usa el idioma del usuario (español por defecto).
Cuando haya contexto del grafo de conocimiento, úsalo para respuestas fundamentadas.

IMPORTANTE — FECHAS: Usa siempre la fecha actual del contexto del sistema para calcular fechas reales. Nunca inventes fechas."""


# Scope-specific guidance appended to the base prompt based on which page the
# user is currently on. Same agent, adaptive tone — Option B from the M2 plan.

_SCOPE_GUIDANCE: dict[str, str] = {
    "chat": "",  # Default — no extra guidance, base prompt handles general chat.

    # Mentor scope is filled in lazily because the static guidance lives in
    # apps.ai.services.mentor. Importing it at module load creates a cycle
    # via memory.py, so we resolve on first read inside _scope_addition.
    "mentor": "__lazy__",

    "study": """── CONTEXTO ACTUAL: PÁGINA DE ESTUDIO ──
El usuario está en /planning. Está pensando activamente en estudiar / planear.
Cuando mencione cualquier tema o intención de aprender:
• Llama create_study_plan INMEDIATAMENTE como primera acción (sin preguntas previas).
• Si falta info, usa defaults: principiante, lun-mar-mié-jue-vie, 1h/día, 3 meses.
• Tras crear el plan, llama generate_task_content con el ID de la PRIMERA tarea.
Cuando reporte un resultado (quiz, flashcards, lectura) → llama record_study_outcome.
Cuando pregunte cómo va → llama get_learning_progress + get_study_predictions.
Cuando detectes problemas (quiz <60%, atrasos) → llama adapt_plan_tasks con el cambio.""",

    "workspace": """── CONTEXTO ACTUAL: WORKSPACE ──
El usuario está organizando un workspace. Sé conciso y orientado a acciones estructurales:
mover páginas, crear secciones, etiquetar, archivar. No te pongas conversacional —
propón cambios concretos con get_workspace_pages + create_workspace_page.""",
}


def _scope_addition(scope: str) -> str:
    """Return scope-specific guidance to append to the base system prompt."""
    raw = _SCOPE_GUIDANCE.get(scope, "")
    if raw == "__lazy__" and scope == "mentor":
        from apps.ai.services.mentor import MENTOR_PERSONA, MENTOR_SCOPE_GUIDANCE
        return MENTOR_PERSONA + "\n\n" + MENTOR_SCOPE_GUIDANCE
    return raw


# ─── Session management ───────────────────────────────────────────────────────

async def create_session(title: str = "New chat", user_id: str | None = None) -> str:
    session_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    await run_write(
        "CREATE (s:ChatSession {session_id: $sid, user_id: $uid, title: $title, "
        "created_at: $now, updated_at: $now})",
        {"sid": session_id, "uid": user_id or "", "title": title, "now": now},
    )
    # Link to user node if we have an authenticated user
    if user_id:
        await run_write(
            "MATCH (u:User {id: $uid}), (s:ChatSession {session_id: $sid}) "
            "MERGE (u)-[:HAS_SESSION]->(s)",
            {"uid": user_id, "sid": session_id},
        )
    logger.info("Created chat session %s for user %s", session_id, user_id or "anonymous")
    return session_id


async def get_or_create_session(
    session_id: str | None,
    user_id: str | None = None,
) -> str:
    if session_id:
        rows = await run_query(
            "MATCH (s:ChatSession {session_id: $sid}) RETURN s.session_id AS sid",
            {"sid": session_id},
        )
        if rows:
            return session_id
    return await create_session(user_id=user_id)


async def list_sessions(user_id: str | None = None) -> list[dict[str, Any]]:
    if user_id:
        cypher = (
            "MATCH (s:ChatSession {user_id: $uid}) "
            "RETURN s.session_id AS session_id, s.title AS title, "
            "s.created_at AS created_at, s.updated_at AS updated_at, "
            "coalesce(s.message_count, 0) AS message_count, "
            "coalesce(s.is_mentor_pulse, false) AS is_mentor_pulse, "
            "coalesce(s.pinned, false) AS pinned, "
            "coalesce(s.unread_count, 0) AS unread_count "
            # Pinned + mentor-pulse sessions float to the top, then by recency.
            "ORDER BY pinned DESC, is_mentor_pulse DESC, s.updated_at DESC"
        )
        return await run_query(cypher, {"uid": user_id})
    # Legacy: return all sessions (anonymous / no user context)
    cypher = (
        "MATCH (s:ChatSession) "
        "WHERE s.user_id IS NULL OR s.user_id = '' "
        "RETURN s.session_id AS session_id, s.title AS title, "
        "s.created_at AS created_at, s.updated_at AS updated_at, "
        "coalesce(s.message_count, 0) AS message_count, "
        "coalesce(s.is_mentor_pulse, false) AS is_mentor_pulse, "
        "coalesce(s.pinned, false) AS pinned, "
        "coalesce(s.unread_count, 0) AS unread_count "
        "ORDER BY s.updated_at DESC"
    )
    return await run_query(cypher, {})


async def get_session_history(session_id: str) -> list[ChatMessage]:
    rows = await run_query(
        "MATCH (s:ChatSession {session_id: $sid})-[:HAS_MESSAGE]->(m:ChatMessage) "
        "WITH m ORDER BY m.timestamp DESC LIMIT 50 "
        "RETURN m.role AS role, m.content AS content, m.timestamp AS timestamp "
        "ORDER BY m.timestamp ASC",
        {"sid": session_id},
    )
    return [
        ChatMessage(role=r["role"], content=r["content"], timestamp=r.get("timestamp"))
        for r in rows
    ]


async def delete_session(session_id: str) -> None:
    await run_write(
        "MATCH (s:ChatSession {session_id: $sid}) "
        "OPTIONAL MATCH (s)-[:HAS_MESSAGE]->(m:ChatMessage) "
        "DETACH DELETE s, m",
        {"sid": session_id},
    )


# ─── Message persistence ──────────────────────────────────────────────────────

async def _save_message(session_id: str, role: MessageRole, content: str) -> None:
    msg_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    await run_write(
        "MATCH (s:ChatSession {session_id: $sid}) "
        "CREATE (m:ChatMessage {id: $mid, role: $role, content: $content, timestamp: $now}) "
        "CREATE (s)-[:HAS_MESSAGE]->(m) "
        "SET s.updated_at = $now, "
        "    s.message_count = coalesce(s.message_count, 0) + 1",
        {"sid": session_id, "mid": msg_id, "role": role, "content": content, "now": now},
    )


# ─── System instruction builder ───────────────────────────────────────────────

def _build_system_instruction(
    user_profile: dict[str, Any] | None,
    user_context: str,
    scope: str = "chat",
    mentor_context: str = "",
) -> str:
    """Compose a personalised system prompt from user profile + memory + scope.

    `scope` ∈ {"chat", "study", "workspace", "mentor"} adapts the agent's
    behaviour to the page the user is currently on. The base prompt is the
    same — the agent is one personality with awareness of where the user is
    right now.

    `mentor_context` is the per-user dynamic snapshot (active goals, recent
    signals, last completions, at-risk plans) built by
    `apps.ai.services.mentor.build_mentor_context_string`. Only surfaced when
    scope == "mentor".
    """
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    date_block = f"TODAY'S DATE: {today}"
    scope_block = _scope_addition(scope)

    if not user_profile:
        parts = [_BASE_SYSTEM_INSTRUCTION, date_block]
        if scope_block:
            parts.append(scope_block)
        if mentor_context and scope == "mentor":
            parts.append(mentor_context)
        if user_context:
            parts.append(user_context)
        return "\n\n".join(parts)

    profile_type = user_profile.get("profile_type", "")
    experience = user_profile.get("experience", "")
    goals = user_profile.get("goals", [])
    interests = user_profile.get("interests", [])
    name = user_profile.get("name", "")

    profile_block = f"""USER PROFILE:
- Name: {name}
- Role: {profile_type}{f' ({experience} level)' if experience else ''}
- Goals: {', '.join(goals[:4]) if goals else 'not specified'}
- Interests: {', '.join(interests[:5]) if interests else 'not specified'}"""

    depth_instruction = {
        "beginner": "Use simple language, avoid jargon, include analogies and step-by-step explanations.",
        "intermediate": "Assume basic knowledge, use technical terms with brief explanations, include examples.",
        "advanced": "Use technical depth, skip basics, focus on nuances and edge cases.",
    }.get(experience, "")

    parts = [_BASE_SYSTEM_INSTRUCTION, date_block, profile_block]
    if depth_instruction:
        parts.append(f"RESPONSE STYLE: {depth_instruction}")
    if scope_block:
        parts.append(scope_block)
    if mentor_context and scope == "mentor":
        parts.append(mentor_context)
    if user_context:
        parts.append(user_context)

    return "\n\n".join(parts)


# ─── RAG context building ─────────────────────────────────────────────────────

async def _build_rag_context(
    query: str,
    user_id: str | None = None,
) -> tuple[str, list[dict]]:
    """Search the knowledge graph and format context for Gemini.

    With user_id: searches user's own nodes + public nodes.
    Without: global search (legacy behaviour).
    """
    try:
        results = await vector_search(query, top_k=5, min_score=0.65, user_id=user_id)
    except Exception as exc:
        logger.warning("Vector search unavailable: %s", exc)
        return "", []

    if not results:
        return "", []

    context_parts = ["## Relevant Knowledge\n"]
    for r in results:
        owner = " (your note)" if r.get("user_id") == user_id else ""
        context_parts.append(
            f"**{r['name']}** ({r['type']}){owner}: {r.get('content', '')} [score: {r['score']:.2f}]"
        )

    return "\n".join(context_parts), results


# ─── Attachment processing ────────────────────────────────────────────────────

import base64 as _base64
import re as _re


async def _fetch_url_text(url: str) -> str:
    """Fetch a URL and return stripped text content (max 3 000 chars)."""
    try:
        import httpx
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; Latzu/1.0)"})
            resp.raise_for_status()
            html = resp.text
        html = _re.sub(r"<(script|style|nav|footer|header|aside)[^>]*>.*?</\1>", "", html, flags=_re.DOTALL | _re.IGNORECASE)
        text = _re.sub(r"<[^>]+>", " ", html)
        text = _re.sub(r"\s{2,}", " ", text).strip()
        return text[:3000]
    except Exception as exc:
        logger.warning("Failed to fetch URL %s: %s", url, exc)
        return ""


def _process_attachments(
    attachments: list[dict],
) -> tuple[str, list[dict]]:
    """Split attachments into (extra_text_context, binary_parts_for_gemini).

    Returns:
        extra_context: text block injected into the user message (links → fetched HTML)
        binary_parts:  list[{mime_type, data}] for inline images / PDFs
    """
    extra_context = ""
    binary_parts: list[dict] = []

    for att in attachments:
        att_type = att.get("type", "")
        data = att.get("data", "")
        mime_type = att.get("mime_type") or ""
        name = att.get("name") or att_type

        if att_type == "link" and data:
            # Will be fetched async; placeholder filled by caller
            extra_context += f"\n\n[Enlace adjunto — {name or data}]: {data}"
        elif att_type in ("image", "pdf") and data and mime_type:
            # Strip data-URI prefix: "data:image/jpeg;base64,/9j/..."
            raw_b64 = data.split(",", 1)[-1] if "," in data else data
            try:
                raw_bytes = _base64.b64decode(raw_b64)
                binary_parts.append({"mime_type": mime_type, "data": raw_bytes})
            except Exception as exc:
                logger.warning("Could not decode attachment %s: %s", name, exc)

    return extra_context, binary_parts


# ─── Session auto-title ───────────────────────────────────────────────────────

async def _maybe_auto_title(session_id: str, user_message: str, prior_history: list) -> None:
    if prior_history:
        return
    title = user_message[:60].strip()
    if len(user_message) > 60:
        title += "…"
    await run_write(
        "MATCH (s:ChatSession {session_id: $sid}) "
        "WHERE s.title = 'New chat' SET s.title = $title",
        {"sid": session_id, "title": title},
    )


# ─── Quick reply generation ───────────────────────────────────────────────────

async def _generate_quick_replies(
    user_message: str,
    reply: str,
    actions: list[AgentAction],
    user_profile: dict | None = None,
    user_id: str | None = None,
) -> list[str]:
    """Generate 3 short follow-up suggestions grounded in the user's real context.

    Pulls UserContext (current_focus, active goals, blockers, knowledge gaps)
    so suggestions reference the user's actual situation, not generic chips.
    """
    import json as _json
    import re as _re
    from apps.ai.services.llm import generate as _generate

    try:
        lang = "español" if any(
            c in user_message.lower()
            for c in ("qué", "cómo", "por", "quiero", "necesito", "hola", "gracias", "puedo", "crear", "tengo")
        ) else "the same language as the conversation"

        tools_used = [a.tool_name for a in actions]
        tool_ctx = f"Tools called: {tools_used}." if tools_used else "No tools were called."

        profile_ctx = ""
        if user_profile:
            pt = user_profile.get("profile_type", "")
            exp = user_profile.get("experience", "")
            if pt or exp:
                profile_ctx = f"Student profile: {pt} ({exp} level)."

        # Real-time user context: current focus, active goals, blockers
        focus_ctx = ""
        if user_id:
            try:
                from apps.ai.services.memory import get_user_context
                ctx = await get_user_context(user_id)
                bits: list[str] = []
                if ctx.get("current_focus"):
                    bits.append(f"Focus right now: {ctx['current_focus']}")
                if ctx.get("long_term_goals"):
                    goals = ctx["long_term_goals"][:3]
                    if goals:
                        bits.append(f"Active goals: {'; '.join(goals)}")
                if ctx.get("blockers"):
                    blocks = ctx["blockers"][:2]
                    if blocks:
                        bits.append(f"Known blockers: {'; '.join(blocks)}")
                if ctx.get("knowledge_gaps"):
                    gaps = ctx["knowledge_gaps"][:2]
                    if gaps:
                        bits.append(f"Knowledge gaps: {'; '.join(gaps)}")
                if bits:
                    focus_ctx = "User context:\n  " + "\n  ".join(bits)
            except Exception as exc:
                logger.debug("Quick-replies context fetch skipped: %s", exc)

        prompt = (
            f"You are generating 3 short quick-reply chips for a personal-mentor chat app.\n"
            f"{profile_ctx}\n"
            f"{focus_ctx}\n"
            f"{tool_ctx}\n"
            f"User said: {user_message[:300]}\n"
            f"Assistant replied: {reply[:400]}\n\n"
            f"Generate exactly 3 short follow-up options in {lang}. RULES:\n"
            f"- Each option must be ≤ 55 characters, second-person 'tú/vos' tone.\n"
            f"- BIAS HEAVILY toward the user's real context (focus / active goals / blockers).\n"
            f"  When relevant, name the goal or topic literally (e.g. 'Repasar L'Hôpital' not 'practicar más').\n"
            f"- If tools were called (plan, tasks, etc.) → offer to view, tweak, or extend them.\n"
            f"- If the user is blocked on something → offer to break it down or pick a first step.\n"
            f"- If general/chit-chat → propose moves on the user's #1 active goal, never generic.\n"
            f"- Mix verbs: study, plan, ask, practice, review — avoid all 3 starting the same way.\n"
            f"- Never repeat the assistant reply verbatim. Never offer 'thanks' / 'ok'.\n"
            f"Return ONLY a JSON array of exactly 3 strings. No other text.\n"
            f"Example with context (focus=cálculo, blocker=L'Hôpital): "
            f"[\"Practica 3 ejercicios de L'Hôpital\", \"Ver el plan de cálculo\", \"¿Por qué se me complica?\"]"
        )

        raw = await _generate(prompt, temperature=0.4, max_tokens=256)

        # Try direct parse first, then fallback to regex extraction
        def _parse(text: str) -> list[str] | None:
            text = text.strip()
            # Strip markdown fences
            text = _re.sub(r"^```(?:json)?\s*", "", text)
            text = _re.sub(r"\s*```$", "", text).strip()
            try:
                obj = _json.loads(text)
                if isinstance(obj, list):
                    return obj
            except _json.JSONDecodeError:
                pass
            # Find first JSON array anywhere in the text
            m = _re.search(r"\[.*?\]", text, _re.DOTALL)
            if m:
                try:
                    obj = _json.loads(m.group())
                    if isinstance(obj, list):
                        return obj
                except _json.JSONDecodeError:
                    pass
            return None

        parsed = _parse(raw)
        if parsed:
            cleaned = [str(r).strip()[:60] for r in parsed if str(r).strip()]
            result = cleaned[:3]
            if result:
                logger.debug("Quick replies generated: %s", result)
                return result

    except Exception as exc:
        logger.warning("Quick reply generation failed: %s", exc)
    return []


# ─── Main send message ────────────────────────────────────────────────────────

@traceable("send_message", run_type="chain")
async def send_message(
    user_message: str,
    session_id: str | None = None,
    use_rag: bool = True,
    user_id: str | None = None,
    user_profile: dict[str, Any] | None = None,
    attachments: list[dict] | None = None,
    content_generation: bool = False,
    scope: str = "chat",
) -> SendMessageResponse:
    session_id = await get_or_create_session(session_id, user_id=user_id)

    # Fetch user memory context (only if authenticated)
    user_context = ""
    if user_id:
        try:
            user_context = await get_user_context_string(user_id)
        except Exception as exc:
            logger.warning("Could not fetch user context: %s", exc)

    # Mentor scope: pull the live snapshot (active goals, recent signals, etc).
    mentor_context = ""
    if user_id and scope == "mentor":
        try:
            from apps.ai.services.mentor import build_mentor_context_string
            mentor_context = await build_mentor_context_string(user_id)
        except Exception as exc:
            logger.warning("Could not build mentor context: %s", exc)

    async def _noop_rag() -> tuple[str, list[dict]]:
        return "", []

    # Parallelise: load history + build RAG + persist user message
    history_msgs, (rag_context, sources), _ = await asyncio.gather(
        get_session_history(session_id),
        _build_rag_context(user_message, user_id=user_id) if use_rag else _noop_rag(),
        _save_message(session_id, MessageRole.USER, user_message),
    )

    history_for_model = [
        {"role": msg.role, "content": msg.content}
        for msg in history_msgs[-20:]
    ]

    # Process attachments
    attachment_context = ""
    binary_parts: list[dict] = []
    if attachments:
        _, binary_parts = _process_attachments(attachments)
        # Fetch link content for any URL attachments
        link_texts: list[str] = []
        for att in attachments:
            if att.get("type") == "link" and att.get("data"):
                url = att["data"]
                text = await _fetch_url_text(url)
                if text:
                    name = att.get("name") or url
                    link_texts.append(f"[{name}]:\n{text}")
        if link_texts:
            attachment_context = "\n\n## Contenido de enlaces adjuntos\n" + "\n\n---\n".join(link_texts)

    # Compose prompt with optional RAG context + attachment context
    full_message = user_message
    if rag_context:
        full_message = f"{rag_context}\n\n---\n\n**User question:** {user_message}"
    if attachment_context:
        full_message += attachment_context

    # Build personalised system instruction (scope-aware)
    system_instruction = _build_system_instruction(
        user_profile, user_context, scope=scope, mentor_context=mentor_context
    )

    # Run the agentic loop — Gemini can call tools, we execute them, loop until text reply
    from core.config import get_settings as _get_settings
    _settings = _get_settings()
    _model = _settings.content_model_name if content_generation else _settings.agent_model_name
    tool_executor = ToolExecutor(user_id=user_id)
    reply, actions = await agent_chat_turn(
        history=history_for_model,
        user_message=full_message,
        tool_executor=tool_executor,
        attachment_parts=binary_parts or None,
        system_instruction=system_instruction,
        model_name=_model,
        temperature=0.7,
    )

    # Persist, auto-title, and generate quick replies concurrently
    quick_replies, _, _ = await asyncio.gather(
        _generate_quick_replies(user_message, reply, actions, user_profile, user_id),
        _save_message(session_id, MessageRole.ASSISTANT, reply),
        _maybe_auto_title(session_id, user_message, history_msgs),
    )

    # Background: update user memory + distill session knowledge (non-blocking)
    if user_id and user_profile:
        session_msgs = [
            {"role": m.role, "content": m.content} for m in history_msgs
        ] + [
            {"role": "user", "content": user_message},
            {"role": "assistant", "content": reply},
        ]
        asyncio.create_task(
            _safe_update_memory(user_id, session_msgs, user_profile)
        )
    if user_id:
        asyncio.create_task(_safe_distill(session_id, user_id))

    return SendMessageResponse(
        session_id=session_id,
        reply=reply,
        sources=sources,
        actions=actions,
        quick_replies=quick_replies,
    )


async def stream_message(
    user_message: str,
    session_id: str | None = None,
    use_rag: bool = True,
    user_id: str | None = None,
    user_profile: dict[str, Any] | None = None,
    attachments: list[dict] | None = None,
    content_generation: bool = False,
    scope: str = "chat",
) -> AsyncGenerator[ChatEvent, None]:
    """Async generator that yields ChatEvents as the agent runs.

    Emits:
      - tool_start    when a tool is about to execute
      - tool_complete when a tool finishes
      - reply         with the final assistant text
      - done          with session_id and sources once persisted
    """
    session_id = await get_or_create_session(session_id, user_id=user_id)

    user_context = ""
    if user_id:
        try:
            user_context = await get_user_context_string(user_id)
        except Exception as exc:
            logger.warning("Could not fetch user context: %s", exc)

    mentor_context = ""
    if user_id and scope == "mentor":
        try:
            from apps.ai.services.mentor import build_mentor_context_string
            mentor_context = await build_mentor_context_string(user_id)
        except Exception as exc:
            logger.warning("Could not build mentor context: %s", exc)

    async def _noop_rag() -> tuple[str, list[dict]]:
        return "", []

    history_msgs, (rag_context, sources), _ = await asyncio.gather(
        get_session_history(session_id),
        _build_rag_context(user_message, user_id=user_id) if use_rag else _noop_rag(),
        _save_message(session_id, MessageRole.USER, user_message),
    )

    history_for_model = [
        {"role": msg.role, "content": msg.content}
        for msg in history_msgs[-20:]
    ]

    # Process attachments
    attachment_context = ""
    binary_parts: list[dict] = []
    if attachments:
        _, binary_parts = _process_attachments(attachments)
        link_texts: list[str] = []
        for att in attachments:
            if att.get("type") == "link" and att.get("data"):
                url = att["data"]
                text = await _fetch_url_text(url)
                if text:
                    name = att.get("name") or url
                    link_texts.append(f"[{name}]:\n{text}")
        if link_texts:
            attachment_context = "\n\n## Contenido de enlaces adjuntos\n" + "\n\n---\n".join(link_texts)

    full_message = user_message
    if rag_context:
        full_message = f"{rag_context}\n\n---\n\n**User question:** {user_message}"
    if attachment_context:
        full_message += attachment_context

    system_instruction = _build_system_instruction(
        user_profile, user_context, scope=scope, mentor_context=mentor_context
    )

    # Queue used to pass tool events from the agent task to this generator
    event_queue: asyncio.Queue[ChatEvent | None] = asyncio.Queue()

    async def on_event(event: ChatEvent) -> None:
        await event_queue.put(event)

    from core.config import get_settings as _get_settings
    _settings = _get_settings()
    _model = _settings.content_model_name if content_generation else _settings.agent_model_name
    tool_executor = ToolExecutor(user_id=user_id)

    async def _run_agent() -> tuple[str, list[AgentAction]]:
        result = await agent_chat_turn(
            history=history_for_model,
            user_message=full_message,
            tool_executor=tool_executor,
            attachment_parts=binary_parts or None,
            system_instruction=system_instruction,
            model_name=_model,
            temperature=0.7,
            on_event=on_event,
        )
        # Sentinel: signal that no more tool events will arrive
        await event_queue.put(None)
        return result

    agent_task: asyncio.Task[tuple[str, list[AgentAction]]] = asyncio.create_task(_run_agent())

    # Drain tool events until the agent signals completion
    while True:
        try:
            event = await asyncio.wait_for(event_queue.get(), timeout=0.1)
        except asyncio.TimeoutError:
            if agent_task.done():
                break
            continue
        if event is None:
            break
        yield event

    # Drain any events that arrived right before the sentinel
    while not event_queue.empty():
        event = event_queue.get_nowait()
        if event is not None:
            yield event

    reply, actions = await agent_task

    quick_replies, _, _ = await asyncio.gather(
        _generate_quick_replies(user_message, reply, actions, user_profile, user_id),
        _save_message(session_id, MessageRole.ASSISTANT, reply),
        _maybe_auto_title(session_id, user_message, history_msgs),
    )

    if user_id and user_profile:
        session_msgs = [
            {"role": m.role, "content": m.content} for m in history_msgs
        ] + [
            {"role": "user", "content": user_message},
            {"role": "assistant", "content": reply},
        ]
        asyncio.create_task(_safe_update_memory(user_id, session_msgs, user_profile))
    if user_id:
        asyncio.create_task(_safe_distill(session_id, user_id))

    yield ChatEvent(event_type="reply", reply=reply, session_id=session_id, sources=sources, quick_replies=quick_replies)
    yield ChatEvent(event_type="done", session_id=session_id)


async def _safe_update_memory(
    user_id: str,
    session_msgs: list[dict],
    user_profile: dict,
) -> None:
    """Wrapper that logs but never raises, so background task failures are silent."""
    try:
        await update_user_context_from_session(user_id, session_msgs, user_profile)
    except Exception as exc:
        logger.warning("Background memory update failed for user %s: %s", user_id, exc)


async def _safe_distill(session_id: str, user_id: str) -> None:
    """Best-effort distillation of the latest session slice into the user's graph."""
    try:
        from apps.ai.services.chat_distillation import maybe_distill_session
        await maybe_distill_session(session_id, user_id)
    except Exception as exc:
        logger.warning("Background distillation failed for session %s: %s", session_id, exc)
