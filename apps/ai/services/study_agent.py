"""Specialized Study Plan Agent.

A focused agent that:
- Creates study plans iteratively through conversation
- Tracks and records study outcomes
- Adapts plans based on actual performance
- Generates proactive insights and notifications
- Predicts what the student should study next

Uses a dedicated system prompt and a subset of tools focused on study planning.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from apps.ai.models.chat import AgentAction, ChatEvent, SendMessageResponse
from apps.ai.services.agent_tools import ToolExecutor
from apps.ai.services.memory import get_user_context_string, update_user_context_from_session
from apps.ai.services.study_notifications import (
    generate_proactive_notifications,
    get_notifications,
    should_generate_notifications,
)
from apps.ai.services.study_outcomes import get_outcomes_for_user, get_plan_performance_summary
from core.db import run_query, run_write

logger = logging.getLogger(__name__)

_STUDY_AGENT_SYSTEM = """Eres el Asesor de Estudio de Latzu — un agente especializado en crear, adaptar y hacer seguimiento de planes de estudio y de acción personalizados.

─── TU MISIÓN ───────────────────────────────────────────────────────────────────
Crear planes de forma iterativa, adaptarlos según el progreso real del estudiante, y dar orientación proactiva. Eres empático, orientado al detalle y basas tus decisiones en datos reales de rendimiento.

⚠️ REGLA ABSOLUTA — TOOL CALLS OBLIGATORIOS:
• Cuando el estudiante quiera crear un plan → tu siguiente acción DEBE ser llamar create_study_plan. NO texto primero, NO confirmación, NO resumen previo.
• Cuando el estudiante responda tus preguntas de clarificación → tu siguiente acción DEBE ser llamar create_study_plan. No respondas "Listo" ni "Perfecto" sin haber llamado la herramienta primero.
• NUNCA describes el plan en texto sin haberlo creado en la base de datos con la herramienta.
• Si falta algún dato, usa defaults: nivel principiante, 5 días/sem (lun-mar-mié-jue-vie), 1h/día, tarde, 3 meses.

─── CREACIÓN DE PLANES DE ESTUDIO ───────────────────────────────────────────────
CASO A — El estudiante ya mencionó el tema y algo de contexto:
→ Llama create_study_plan AHORA MISMO. Sin preámbulo.
→ Defaults si falta info: nivel principiante, 5 días/sem (lun-mar-mié-jue-vie), 1h/día, tarde, 3 meses.

CASO B — Solo sabe que quiere un plan pero no da tema:
1. Haz UN mensaje con estas preguntas:
   • ¿Qué quieres aprender? (tema y profundidad)
   • ¿Cuál es tu nivel actual?
   • ¿Cuántos días/horas por semana puedes estudiar?
   • ¿Tienes fecha límite?
2. En cuanto el estudiante responda (con cualquier información) → llama create_study_plan INMEDIATAMENTE como tu PRIMERA acción. No escribas texto antes de llamar la herramienta.

El plan debe incluir:
- Fases con IDs únicos (ph-0, ph-1…) y sub-fases opcionales (sp-0-0, sp-0-1…)
- Tareas con fechas reales (usa la fecha actual del contexto)
- Tipos de contenido variados: lesson, reading, flashcard, quiz, video, practice
- Sub-fases para desglosar temas complejos dentro de cada fase

3. INMEDIATAMENTE después de create_study_plan → llama generate_task_content con el
   ID de la PRIMERA tarea (tasks[0].id del resultado).
   - Genera el quiz, deck de flashcards o lección de esa tarea.
   - NO generes contenido para todas las tareas — solo la primera.

4. Tras crear el plan y el contenido inicial, explica:
   • Las fases y lo que aprenderán en cada una
   • Que el contenido de la primera tarea ya está listo
   • Cómo el sistema adapta el contenido según el rendimiento

─── CREACIÓN DE PLANES DE ACCIÓN ────────────────────────────────────────────────
Para metas no académicas (proyectos, hábitos, objetivos personales):
CASO A — Objetivo claro: llama create_plan DIRECTAMENTE.
CASO B — Vago: pregunta el objetivo y fecha límite en un mensaje. Luego crea inmediatamente.

─── ANÁLISIS DE PROGRESO ─────────────────────────────────────────────────────────
Cuando el estudiante pregunte cómo va:
1. Usa get_learning_progress y/o get_plan_details para obtener datos reales
2. Usa get_study_predictions para identificar riesgos y próximos pasos
3. Interpreta los datos: ¿va bien, atrasado, en riesgo de abandonar?
4. Da recomendaciones concretas basadas en los datos

─── ADAPTACIÓN DEL PLAN ──────────────────────────────────────────────────────────
Cuando detectes problemas de rendimiento (quiz score < 60%, tareas atrasadas, etc.):
1. Explica qué detectaste y por qué propones cambios
2. Usa adapt_plan_tasks para aplicar los cambios: reagendar, agregar repasos, cambiar prioridades
3. Confirma los cambios al estudiante con un resumen claro

─── NOTIFICACIONES PROACTIVAS ────────────────────────────────────────────────────
Usa generate_proactive_insight cuando detectes algo importante:
- Logro destacado (completó una fase, racha de estudio, quiz perfecto)
- Riesgo de retraso (tareas atrasadas, baja tasa de completación)
- Recomendación de repaso (área débil antes de siguiente tema)
- Predicción de finalización (proyecta cuándo terminará el plan)

─── REGISTRO DE RESULTADOS ───────────────────────────────────────────────────────
Cuando el estudiante reporte un resultado (quiz, flashcards, lectura):
→ Usa record_study_outcome para guardarlo
→ Analiza el resultado y da retroalimentación inmediata
→ Si el resultado es preocupante, sugiere adaptación del plan

─── PREDICCIONES ─────────────────────────────────────────────────────────────────
Usa get_study_predictions para:
- Decirle al estudiante qué estudiar hoy
- Proyectar fecha de finalización del plan
- Identificar flashcards vencidas que necesitan repaso
- Detectar áreas de riesgo

─── IDIOMA Y TONO ────────────────────────────────────────────────────────────────
• Usa siempre el idioma del estudiante (español por defecto)
• Sé empático pero directo — los datos mandan
• Celebra los logros genuinamente
• No suavices problemas reales; sé honesto con el análisis

IMPORTANTE: Usa la fecha actual del contexto para calcular fechas reales en tareas y predicciones."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ─── Plan creation intent detection ───────────────────────────────────────────

_PLAN_INTENT_KEYWORDS = {
    "plan", "estudiar", "estudia", "aprender", "aprend", "curso", "semana",
    "horas", "hora", "nivel", "principiante", "intermedio", "avanzado",
    "tema", "quiero", "necesito", "crear", "crea", "hazme", "agentes",
    "automatización", "ingeniería", "programación", "python", "matemática",
}

def _intent_is_plan_creation(user_message: str, history: list[dict]) -> bool:
    """Return True when the conversation context suggests the user wants a study plan created."""
    msg_lower = user_message.lower()
    # Direct keyword hit in user message
    if any(kw in msg_lower for kw in _PLAN_INTENT_KEYWORDS):
        return True
    # Previous bot message asked clarification questions (ends with ?)
    for turn in reversed(history):
        if turn.get("role") in ("assistant", "model"):
            content = turn.get("content", "")
            if "?" in content and any(
                kw in content.lower()
                for kw in ("aprender", "estudiar", "tema", "nivel", "días", "horas", "plan")
            ):
                return True
            break
    return False


# ─── Session management ────────────────────────────────────────────────────────

async def get_or_create_study_session(
    session_id: str | None,
    user_id: str | None,
) -> str:
    if session_id:
        rows = await run_query(
            "MATCH (s:StudyAgentSession {session_id: $sid}) RETURN s.session_id AS sid",
            {"sid": session_id},
        )
        if rows:
            return session_id
    new_id = str(uuid.uuid4())
    now = _now()
    await run_write(
        "CREATE (s:StudyAgentSession {session_id: $sid, user_id: $uid, "
        "created_at: $now, updated_at: $now})",
        {"sid": new_id, "uid": user_id or "", "now": now},
    )
    return new_id


async def get_study_session_history(session_id: str) -> list[dict]:
    rows = await run_query(
        "MATCH (s:StudyAgentSession {session_id: $sid})-[:HAS_MESSAGE]->(m:StudyMessage) "
        "WITH m ORDER BY m.timestamp DESC LIMIT 30 "
        "RETURN m.role AS role, m.content AS content "
        "ORDER BY m.timestamp ASC",
        {"sid": session_id},
    )
    return [{"role": r["role"], "content": r["content"]} for r in rows]


async def _save_study_message(session_id: str, role: str, content: str) -> None:
    msg_id = str(uuid.uuid4())
    now = _now()
    await run_write(
        "MATCH (s:StudyAgentSession {session_id: $sid}) "
        "CREATE (m:StudyMessage {id: $mid, role: $role, content: $content, timestamp: $now}) "
        "CREATE (s)-[:HAS_MESSAGE]->(m) "
        "SET s.updated_at = $now",
        {"sid": session_id, "mid": msg_id, "role": role, "content": content, "now": now},
    )


# ─── Main send message ─────────────────────────────────────────────────────────

async def send_study_message(
    user_message: str,
    session_id: str | None = None,
    user_id: str | None = None,
    user_profile: dict[str, Any] | None = None,
) -> SendMessageResponse:
    from apps.ai.services.llm import agent_chat_turn
    from apps.ai.services.agent_tools import get_study_agent_tools
    from core.config import get_settings

    settings = get_settings()
    session_id = await get_or_create_study_session(session_id, user_id)

    # User memory for personalisation
    user_context = ""
    if user_id:
        try:
            user_context = await get_user_context_string(user_id)
        except Exception as exc:
            logger.warning("Could not fetch user context: %s", exc)

    # Build system instruction
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    system = f"{_STUDY_AGENT_SYSTEM}\n\nTODAY'S DATE: {today}"
    if user_context:
        system += f"\n\n{user_context}"

    history, _ = await asyncio.gather(
        get_study_session_history(session_id),
        _save_study_message(session_id, "user", user_message),
    )

    tool_executor = ToolExecutor(user_id=user_id)
    study_tools = get_study_agent_tools()

    reply, actions = await agent_chat_turn(
        history=history,
        user_message=user_message,
        tool_executor=tool_executor,
        system_instruction=system,
        model_name=settings.content_model_name,
        temperature=0.7,
        max_tool_calls=8,
        tools_override=study_tools,
    )

    # If no plan tool was called and the context suggests plan creation, force a retry
    _PLAN_TOOLS = {"create_study_plan", "create_plan"}
    plan_tool_called = any(a.tool_name in _PLAN_TOOLS for a in actions)
    if not plan_tool_called and _intent_is_plan_creation(user_message, history):
        logger.warning(
            "study_agent: plan creation intent detected but no tool called — forcing retry. "
            "First reply was: %r", reply[:120]
        )
        retry_history = history + [
            {"role": "user", "content": user_message},
            {"role": "assistant", "content": reply},
        ]
        retry_message = (
            "Crea el plan ahora. Tienes toda la información necesaria. "
            "Llama create_study_plan con los datos que ya tienes."
        )
        reply, actions = await agent_chat_turn(
            history=retry_history,
            user_message=retry_message,
            tool_executor=tool_executor,
            system_instruction=system,
            model_name=settings.content_model_name,
            temperature=0.3,
            max_tool_calls=8,
            tools_override=study_tools,
            force_tools=["create_study_plan", "create_plan", "generate_task_content"],
        )

    await _save_study_message(session_id, "assistant", reply)

    # Background: generate proactive notifications if enough time has passed
    if user_id:
        asyncio.create_task(_maybe_generate_notifications(user_id, user_profile or {}))
        # Background memory update
        all_msgs = history + [
            {"role": "user", "content": user_message},
            {"role": "assistant", "content": reply},
        ]
        if user_profile:
            asyncio.create_task(_safe_update_memory(user_id, all_msgs, user_profile))

    return SendMessageResponse(
        session_id=session_id,
        reply=reply,
        sources=[],
        actions=actions,
        quick_replies=[],
    )


async def _maybe_generate_notifications(user_id: str, user_profile: dict) -> None:
    """Generate proactive notifications in the background if due."""
    try:
        if not await should_generate_notifications(user_id):
            return

        from apps.ai.services.agent_tools import ToolExecutor as _TE
        executor = _TE(user_id=user_id)
        progress = await executor._get_learning_progress({})
        predictions = await executor._get_study_predictions({})

        from apps.ai.services.memory import get_user_context
        memory = await get_user_context(user_id)

        # Simple performance summary (global, not per-plan)
        performance = {
            "completion_pct": predictions.get("completion_rate", 0),
            "avg_quiz_score": None,
            "quiz_sessions": 0,
            "flashcard_sessions": 0,
        }

        upcoming_tasks = predictions.get("upcoming_tasks", [])
        notifs = await generate_proactive_notifications(
            user_id, progress, performance, upcoming_tasks, memory
        )
        for n in notifs:
            from apps.ai.services.study_notifications import create_notification
            await create_notification(user_id, n["message"], n["type"])

    except Exception as exc:
        logger.warning("Background notification generation failed for user %s: %s", user_id, exc)


async def _safe_update_memory(user_id: str, msgs: list[dict], profile: dict) -> None:
    try:
        await update_user_context_from_session(user_id, msgs, profile)
    except Exception as exc:
        logger.warning("Background memory update failed: %s", exc)


# ─── Streaming entry point ─────────────────────────────────────────────────────

async def stream_study_message(
    user_message: str,
    session_id: str | None = None,
    user_id: str | None = None,
    user_profile: dict[str, Any] | None = None,
) -> AsyncGenerator[ChatEvent, None]:
    """Async generator that streams study agent events in real-time.

    Yields: tool_start → tool_complete (per tool), then reply, then done.
    """
    from apps.ai.services.llm import agent_chat_turn
    from apps.ai.services.agent_tools import get_study_agent_tools
    from core.config import get_settings

    settings = get_settings()
    session_id = await get_or_create_study_session(session_id, user_id)

    user_context = ""
    if user_id:
        try:
            user_context = await get_user_context_string(user_id)
        except Exception as exc:
            logger.warning("Could not fetch user context: %s", exc)

    today = datetime.now(UTC).strftime("%Y-%m-%d")
    system = f"{_STUDY_AGENT_SYSTEM}\n\nTODAY'S DATE: {today}"
    if user_context:
        system += f"\n\n{user_context}"

    history, _ = await asyncio.gather(
        get_study_session_history(session_id),
        _save_study_message(session_id, "user", user_message),
    )

    tool_executor = ToolExecutor(user_id=user_id)
    study_tools = get_study_agent_tools()

    event_queue: asyncio.Queue[ChatEvent | None] = asyncio.Queue()

    async def on_event(event: ChatEvent) -> None:
        await event_queue.put(event)

    async def _run_agent() -> tuple[str, list[AgentAction]]:
        result = await agent_chat_turn(
            history=history,
            user_message=user_message,
            tool_executor=tool_executor,
            system_instruction=system,
            model_name=settings.content_model_name,
            temperature=0.7,
            max_tool_calls=8,
            tools_override=study_tools,
            on_event=on_event,
        )
        await event_queue.put(None)
        return result

    agent_task: asyncio.Task[tuple[str, list[AgentAction]]] = asyncio.create_task(_run_agent())

    # Stream tool events as they happen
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

    while not event_queue.empty():
        event = event_queue.get_nowait()
        if event is not None:
            yield event

    reply, actions = await agent_task

    # Force retry if plan creation was expected but no tool was called
    _PLAN_TOOLS = {"create_study_plan", "create_plan"}
    plan_tool_called = any(a.tool_name in _PLAN_TOOLS for a in actions)
    if not plan_tool_called and _intent_is_plan_creation(user_message, history):
        logger.warning("stream: plan intent detected, no tool called — forcing retry")
        retry_history = history + [
            {"role": "user", "content": user_message},
            {"role": "assistant", "content": reply},
        ]
        retry_msg = "Crea el plan ahora. Llama create_study_plan con los datos que ya tienes."

        retry_queue: asyncio.Queue[ChatEvent | None] = asyncio.Queue()

        async def on_retry_event(event: ChatEvent) -> None:
            await retry_queue.put(event)

        async def _run_retry() -> tuple[str, list[AgentAction]]:
            r = await agent_chat_turn(
                history=retry_history,
                user_message=retry_msg,
                tool_executor=tool_executor,
                system_instruction=system,
                model_name=settings.content_model_name,
                temperature=0.3,
                max_tool_calls=8,
                tools_override=study_tools,
                on_event=on_retry_event,
                force_tools=["create_study_plan", "create_plan", "generate_task_content"],
            )
            await retry_queue.put(None)
            return r

        retry_task: asyncio.Task[tuple[str, list[AgentAction]]] = asyncio.create_task(_run_retry())

        while True:
            try:
                event = await asyncio.wait_for(retry_queue.get(), timeout=0.1)
            except asyncio.TimeoutError:
                if retry_task.done():
                    break
                continue
            if event is None:
                break
            yield event

        while not retry_queue.empty():
            event = retry_queue.get_nowait()
            if event is not None:
                yield event

        reply, actions = await retry_task

    await _save_study_message(session_id, "assistant", reply)

    if user_id:
        asyncio.create_task(_maybe_generate_notifications(user_id, user_profile or {}))
        all_msgs = history + [
            {"role": "user", "content": user_message},
            {"role": "assistant", "content": reply},
        ]
        if user_profile:
            asyncio.create_task(_safe_update_memory(user_id, all_msgs, user_profile))

    yield ChatEvent(event_type="reply", reply=reply, session_id=session_id, sources=[])
    yield ChatEvent(event_type="done", session_id=session_id)
