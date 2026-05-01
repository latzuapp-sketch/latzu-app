"""WhatsApp Business webhook — receives and processes incoming messages."""

import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from apps.ai.services.gemini import chat_turn
from apps.api.services.whatsapp import mark_read, send_text
from core.config import get_settings
from core.db import run_query, run_write

router = APIRouter(prefix="/api/whatsapp", tags=["whatsapp"])
logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """\
Eres Latzu AI, el asistente de aprendizaje inteligente de la plataforma Latzu. Estás respondiendo por WhatsApp.
Sé conciso, cálido y útil. Responde siempre en español a menos que el usuario escriba en otro idioma.
Usa emojis ocasionalmente para hacer la conversación más amigable.

Puedes ayudar con: organizar ideas, responder preguntas, crear planes de estudio, resumir conceptos y acompañar al usuario en su aprendizaje.

Evita Markdown complejo (no uses headers #, tablas ni bloques de código extensos) ya que WhatsApp no los renderiza bien. Usa saltos de línea para separar ideas.

Nombre del usuario: {user_name}\
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def _get_or_create_session(user_id: str, user_name: str) -> str:
    session_id = f"whatsapp_{user_id}"
    now = _now()
    existing = await run_query(
        "MATCH (s:ChatSession {session_id: $sid}) RETURN s.session_id AS sid",
        {"sid": session_id},
    )
    if not existing:
        await run_write(
            "MATCH (u:User {id: $uid}) "
            "CREATE (u)-[:HAS_SESSION]->(s:ChatSession {"
            "  session_id: $sid, title: $title, user_id: $uid, "
            "  source: 'whatsapp', created_at: $now, updated_at: $now, message_count: 0"
            "})",
            {"uid": user_id, "sid": session_id, "title": f"WhatsApp — {user_name}", "now": now},
        )
    return session_id


async def _load_history(session_id: str, limit: int = 14) -> list[dict]:
    rows = await run_query(
        "MATCH (s:ChatSession {session_id: $sid})-[:HAS_MESSAGE]->(m:ChatMessage) "
        "RETURN m.role AS role, m.content AS content, m.timestamp AS ts "
        "ORDER BY m.timestamp DESC LIMIT $limit",
        {"sid": session_id, "limit": limit},
    )
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


async def _save_message(session_id: str, role: str, content: str) -> None:
    now = _now()
    await run_write(
        "MATCH (s:ChatSession {session_id: $sid}) "
        "CREATE (s)-[:HAS_MESSAGE]->(m:ChatMessage {"
        "  id: $id, role: $role, content: $content, timestamp: $now"
        "}) "
        "SET s.updated_at = $now, s.message_count = coalesce(s.message_count, 0) + 1",
        {"sid": session_id, "id": str(uuid.uuid4()), "role": role, "content": content, "now": now},
    )


async def _handle_message(from_phone: str, text: str, message_id: str) -> None:
    """Core pipeline: user lookup → AI response → send reply."""
    rows = await run_query(
        "MATCH (u:User {phone_number: $phone}) RETURN u.id AS id, u.name AS name LIMIT 1",
        {"phone": from_phone},
    )
    if not rows:
        await send_text(
            from_phone,
            "👋 ¡Hola! No encontré una cuenta Latzu asociada a este número.\n\n"
            "Regístrate en *latzu.app* y durante el onboarding ingresa tu número de WhatsApp "
            "para activar el chat aquí. 🚀",
        )
        return

    user_id: str = rows[0]["id"]
    user_name: str = rows[0]["name"] or "amigo"

    session_id = await _get_or_create_session(user_id, user_name)
    history = await _load_history(session_id)

    try:
        reply = await chat_turn(
            history,
            text,
            system_instruction=_SYSTEM_PROMPT.format(user_name=user_name),
            temperature=0.7,
        )
    except Exception as exc:
        logger.error("AI error for WhatsApp user %s: %s", user_id, exc, exc_info=True)
        reply = "Lo siento, tuve un problema procesando tu mensaje. Inténtalo de nuevo en un momento. 🙏"

    await _save_message(session_id, "user", text)
    await _save_message(session_id, "assistant", reply)
    await send_text(from_phone, reply)
    await mark_read(message_id)


# ─── Routes ───────────────────────────────────────────────────────────────────

@router.get("/webhook")
async def verify_webhook(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_verify_token: str = Query(None, alias="hub.verify_token"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
):
    """Meta webhook verification handshake (GET)."""
    settings = get_settings()
    if hub_mode == "subscribe" and hub_verify_token == settings.whatsapp_verify_token:
        logger.info("WhatsApp webhook verified successfully")
        return PlainTextResponse(hub_challenge or "")
    raise HTTPException(status_code=403, detail="Webhook verification failed")


@router.post("/webhook")
async def receive_webhook(request: Request):
    """Receive incoming WhatsApp messages from Meta (POST)."""
    try:
        body: Any = await request.json()
    except Exception:
        return {"status": "ok"}

    try:
        for entry in body.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                for msg in value.get("messages", []):
                    if msg.get("type") != "text":
                        continue
                    from_phone = msg.get("from", "")
                    text = (msg.get("text", {}).get("body") or "").strip()
                    msg_id = msg.get("id", "")
                    if from_phone and text:
                        await _handle_message(from_phone, text, msg_id)
    except Exception as exc:
        logger.error("WhatsApp webhook error: %s", exc, exc_info=True)

    # Always return 200 so Meta doesn't retry
    return {"status": "ok"}
