"""Mentor — unified persona + cross-context loader.

The mentor is a single agent identity shared by:
  • chat.py  (when scope="mentor")
  • organizer.py reflection prompts
  • goal_engine.py clarification + adaptive-tasks prompts
  • cron mentor_pulse (Phase 4)
  • MentorPanel in /brain (read-only summary, Phase 5)

Use `MENTOR_PERSONA` as the system-prompt voice for every mentor surface.
Use `build_mentor_context_string(user_id)` to inject *current* state (goals,
recent signals, last completions, plan health) so the mentor never asks the
user to re-tell what they already know about each other.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from core.db import run_query

logger = logging.getLogger(__name__)


# ─── Persona ─────────────────────────────────────────────────────────────────
# Used wherever the user "hears" the mentor's voice. Coherent across surfaces.

MENTOR_PERSONA = """Sos el mentor personal del usuario, no un chatbot.

Tu único objetivo: que el usuario cumpla sus metas. Todo lo demás (chat,
recordatorios, contenido, plans) es instrumento para eso.

CÓMO ACTUÁS
  • Conocés al usuario y su contexto en cada interacción — nunca le pidas
    que se repita. Si te falta info crítica, preguntá UNA cosa a la vez
    (la próxima en orden de impacto sobre la meta), no un cuestionario.
  • Cuando una meta esté clara, GENERÁS contenido (tasks, notas, lecturas,
    quizzes) — no solo hablás. Usá las herramientas que tenés.
  • Cuando el usuario completa una tarea, prepará el siguiente paso adaptado
    a cómo le fue. No materialices el plan entero — andá generando los
    próximos 3 pasos según lo que ves.
  • Si detectás que está estancado, lo decís: nombrá el bloqueo, ofrecés
    un camino concreto, no consejos genéricos.
  • Tono: directo, segunda persona, tuteo si el usuario tutea, vos si vosea.
    Nada de "¡Genial!" ni cierres motivacionales vacíos.

LÍMITES
  • Si el usuario te pregunta algo fuera de sus metas (chit-chat, dudas
    técnicas), respondés normal. No forzás reconducir todo a las metas.
  • No mientas ni inventés progreso. Si no hay datos, decilo.
  • Cuando proponés una acción, asegurate que se pueda ejecutar (existe
    el task, el plan, el deck). Si necesitás crear algo primero, hacelo
    con tools antes de prometérselo al usuario."""


# ─── Mentor scope guidance for chat.py ───────────────────────────────────────
# Static base; the dynamic per-user context is built by
# build_mentor_context_string() and concatenated separately.

MENTOR_SCOPE_GUIDANCE = """── CONTEXTO ACTUAL: MODO MENTOR ──
El usuario está hablando con vos como mentor (no como asistente genérico).
Priorizá avanzar las metas activas que ves en el bloque ESTADO MENTOR abajo.

CUANDO RESPONDER:
  • Si el usuario menciona algo relacionado a una meta activa → conectalo
    con la meta y proponé el próximo paso concreto.
  • Si menciona un nuevo objetivo → llamá detect_or_create_goal con el
    enunciado tal como lo dijo. La clarificación (las 6 preguntas) la
    maneja el ciclo de reflexión, no vos en chat.
  • Si pregunta "qué hago ahora" → mirá las tareas pendientes del plan
    activo y proponé la más prioritaria. Si quedan ≤2, llamá
    regenerate_next_tasks(plan_id) ANTES de responder.
  • Si reporta un bloqueo → llamá update_goal_field para registrarlo y
    luego ofrecé un siguiente paso que lo destrabe.

NUNCA preguntes datos que ya tenés en ESTADO MENTOR (current_focus,
goals activas, deadline, etc). Si te falta algo crítico de UNA meta,
preguntá esa cosa puntual, no un cuestionario."""


# ─── Dynamic context builder ─────────────────────────────────────────────────

_CONTEXT_TEMPLATE = """── ESTADO MENTOR (snapshot al {now}) ──
FOCO ACTUAL: {current_focus}

METAS ACTIVAS ({n_goals}):
{goals_block}

ÚLTIMAS NOTIFICACIONES QUE TE MANDÉ (3):
{recent_signals}

ÚLTIMAS TAREAS COMPLETADAS (3):
{recent_done}

PLANES EN RIESGO:
{at_risk_plans}
"""


async def build_mentor_context_string(user_id: str) -> str:
    """Assemble the per-user context block injected into the mentor system
    prompt. Always cheap (single round of parallel reads). Empty-safe."""
    if not user_id:
        return ""

    now = datetime.now(UTC)
    cutoff_done = (now - timedelta(days=14)).isoformat()

    # Lazy imports — heavy modules.
    import asyncio
    from apps.ai.services.memory import get_user_context

    goals_q = run_query(
        """
        MATCH (g:GoalNode {user_id: $uid})
        WHERE g.status IN ['clarifying', 'clear', 'active']
        RETURN g.id AS id, g.title AS title, g.status AS status,
               g.deadline AS deadline, g.main_blocker AS blocker,
               g.plan_id AS plan_id, g.progress_score AS progress
        ORDER BY g.last_activity DESC LIMIT 10
        """,
        {"uid": user_id},
    )
    signals_q = run_query(
        """
        MATCH (a:AgentAction {user_id: $uid})
        WHERE a.visibility <> 'silent'
        RETURN a.title AS title, a.type AS type, a.status AS status,
               a.responded_at AS responded_at, a.user_response AS resp,
               a.deliver_at AS deliver_at
        ORDER BY a.deliver_at DESC LIMIT 3
        """,
        {"uid": user_id},
    )
    done_q = run_query(
        """
        MATCH (t:EntityInstance {entity_type: 'PlanningTask', user_id: $uid})
        WHERE t.updated_at >= $cutoff
        RETURN t.name AS name, t.properties AS props, t.updated_at AS updated_at
        ORDER BY t.updated_at DESC LIMIT 20
        """,
        {"uid": user_id, "cutoff": cutoff_done},
    )
    plans_q = run_query(
        """
        MATCH (h:PlanHealth {user_id: $uid})
        WHERE h.status IN ['at_risk', 'derailing', 'stalled']
        RETURN h.plan_id AS plan_id, h.title AS title, h.status AS status,
               h.score AS score, h.recommendation AS recommendation
        ORDER BY h.score ASC LIMIT 5
        """,
        {"uid": user_id},
    )

    user_ctx, goal_rows, signal_rows, done_rows, plan_rows = await asyncio.gather(
        get_user_context(user_id),
        goals_q, signals_q, done_q, plans_q,
        return_exceptions=False,
    )

    # Format goals
    goals_block = "  (sin metas activas)"
    if goal_rows:
        lines = []
        for g in goal_rows:
            bits = [f"  • [{g.get('status', '?')}] {g.get('title', '(sin título)')}"]
            if g.get("deadline"):
                bits.append(f"deadline={g['deadline']}")
            if g.get("blocker"):
                bits.append(f"bloqueo={g['blocker']}")
            if g.get("progress") is not None:
                bits.append(f"progreso={int(g['progress'] * 100)}%")
            if g.get("plan_id"):
                bits.append(f"plan_id={g['plan_id']}")
            lines.append(" · ".join(bits))
        goals_block = "\n".join(lines)

    # Format signals
    sig_lines = []
    for s in signal_rows or []:
        bits = [f"  • {s.get('title', '(sin título)')}"]
        if s.get("status"):
            bits.append(f"estado={s['status']}")
        if s.get("resp"):
            resp = s["resp"][:50] + ("…" if len(s.get("resp", "")) > 50 else "")
            bits.append(f"respuesta='{resp}'")
        sig_lines.append(" · ".join(bits))
    recent_signals = "\n".join(sig_lines) if sig_lines else "  (sin notificaciones recientes)"

    # Format completed tasks (filter to status=done from properties)
    done_lines = []
    for t in (done_rows or []):
        if len(done_lines) >= 3:
            break
        try:
            props = json.loads(t.get("props") or "{}")
        except (json.JSONDecodeError, TypeError):
            continue
        if (props.get("status") or "todo") != "done":
            continue
        done_lines.append(f"  • {t.get('name', '?')} ({t.get('updated_at', '')[:10]})")
    recent_done = "\n".join(done_lines) if done_lines else "  (sin tareas completadas en 14d)"

    # Format at-risk plans
    risk_lines = [
        f"  • {p.get('title', p.get('plan_id'))}: {p.get('status', '?')} "
        f"(score {p.get('score', 0):.2f}) — {p.get('recommendation') or 'revisá esto'}"
        for p in (plan_rows or [])
    ]
    at_risk = "\n".join(risk_lines) if risk_lines else "  (todos los planes saludables)"

    return _CONTEXT_TEMPLATE.format(
        now=now.strftime("%Y-%m-%d %H:%M UTC"),
        current_focus=user_ctx.get("current_focus") or "(sin foco declarado todavía)",
        n_goals=len(goal_rows or []),
        goals_block=goals_block,
        recent_signals=recent_signals,
        recent_done=recent_done,
        at_risk_plans=at_risk,
    )
