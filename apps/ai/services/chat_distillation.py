"""Chat distillation — extract durable knowledge from chat sessions.

After each conversation turn the platform should *learn* something. This
service incrementally:
  1. Reads only the new messages added since the last distillation.
  2. Runs a cheap LLM relevance gate to skip pure chit-chat / tool noise.
  3. Reuses the standard extraction pipeline to produce KnowledgeNodes.
  4. Creates a `SessionNote` (a KnowledgeNode of type='note') that links
     the chat session to the concepts it produced — so the user can see
     "lo que aprendí hablando con el agente" in /brain.

Idempotent at the session level via a per-session counter (`distill_message_count`).
Always runs as `asyncio.create_task` — never blocks the chat reply.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from apps.ai.models.extraction import ContentType, ExtractionRequest
from apps.ai.services.embeddings import store_embedding
from apps.ai.services.extraction import extract_and_save
from apps.ai.services.llm import generate_json
from core.db import run_query, run_write

logger = logging.getLogger(__name__)


# Run every N new messages (user+assistant counted separately).
_DISTILL_THROTTLE_TURNS = 4
# Skip very short slices entirely.
_MIN_TRANSCRIPT_CHARS = 200
# Excerpt size kept on the SessionNote.
_NOTE_EXCERPT_CHARS = 2000


_RELEVANCE_PROMPT = """\
Eres un filtro de relevancia para un grafo de conocimiento personal.

Dado un fragmento reciente de conversación entre un usuario y un asistente,
decides si vale la pena guardar lo aprendido como nodos durables en la
memoria del usuario.

Responde SOLO con JSON:
{"save": true|false, "topic": "...", "reason": "..."}

save=true cuando el fragmento contenga al menos una de:
  • Explicación de un concepto, teoría, método o framework
  • Hechos concretos que el usuario podría querer recordar
  • Decisiones o planes formados, preferencias expresadas
  • Insights o realizaciones del usuario
  • Información sobre un proyecto/meta del usuario que no será obvia después

save=false para:
  • Saludos, agradecimientos, chit-chat
  • Confirmaciones de uso de herramientas ("listo, lo hice")
  • Mensajes muy cortos sin contenido sustantivo

Si save=true: "topic" es un título de ≤8 palabras en español.
"""


# ─── Persistence helpers ─────────────────────────────────────────────────────


async def _read_distill_state(session_id: str) -> tuple[str | None, int]:
    rows = await run_query(
        "MATCH (s:ChatSession {session_id: $sid}) "
        "RETURN s.last_distilled_at AS ts, coalesce(s.distill_message_count, 0) AS count",
        {"sid": session_id},
    )
    if not rows:
        return None, 0
    return rows[0].get("ts"), int(rows[0].get("count") or 0)


async def _read_messages_after(
    session_id: str, skip: int
) -> list[dict[str, str]]:
    rows = await run_query(
        "MATCH (s:ChatSession {session_id: $sid})-[:HAS_MESSAGE]->(m:ChatMessage) "
        "RETURN m.role AS role, m.content AS content, m.timestamp AS ts "
        "ORDER BY m.timestamp ASC "
        "SKIP $skip",
        {"sid": session_id, "skip": skip},
    )
    return [
        {"role": r.get("role", ""), "content": r.get("content", "") or ""}
        for r in rows
    ]


async def _mark_distilled(session_id: str, total_message_count: int) -> None:
    await run_write(
        "MATCH (s:ChatSession {session_id: $sid}) "
        "SET s.last_distilled_at = $now, s.distill_message_count = $count",
        {
            "sid": session_id,
            "now": datetime.now(UTC).isoformat(),
            "count": total_message_count,
        },
    )


# ─── Relevance gate ──────────────────────────────────────────────────────────


async def _passes_relevance_gate(transcript: str) -> tuple[bool, str]:
    try:
        result = await generate_json(
            prompt=transcript,
            system_instruction=_RELEVANCE_PROMPT,
            temperature=0.0,
        )
    except Exception as exc:
        logger.warning("Distill relevance gate failed: %s", exc)
        return False, ""

    if not isinstance(result, dict):
        return False, ""
    return bool(result.get("save")), str(result.get("topic") or "Conversación")


# ─── Session note creation ──────────────────────────────────────────────────


async def _create_session_note(
    *,
    user_id: str,
    session_id: str,
    topic: str,
    excerpt: str,
    concept_ids: list[str],
) -> str | None:
    note_id = f"session-note::{uuid.uuid4()}"
    now = datetime.now(UTC).isoformat()
    title = f"Conversación: {topic}"

    try:
        await run_write(
            "MERGE (n:KnowledgeNode {id: $id}) "
            "SET n.name = $name, n.type = 'note', n.content = $content, "
            "n.source_ref = $source_ref, n.user_id = $uid, n.visibility = 'private', "
            "n.created_at = $now, n.updated_at = $now",
            {
                "id": note_id,
                "name": title,
                "content": excerpt[:_NOTE_EXCERPT_CHARS],
                "source_ref": f"chat:{session_id}",
                "uid": user_id,
                "now": now,
            },
        )
        await run_write(
            "MATCH (u:User {id: $uid}), (n:KnowledgeNode {id: $nid}) "
            "MERGE (u)-[:OWNS]->(n)",
            {"uid": user_id, "nid": note_id},
        )
        await run_write(
            "MATCH (s:ChatSession {session_id: $sid}), (n:KnowledgeNode {id: $nid}) "
            "MERGE (n)-[:DERIVED_FROM]->(s)",
            {"sid": session_id, "nid": note_id},
        )
        for cid in concept_ids:
            await run_write(
                "MATCH (note:KnowledgeNode {id: $nid}), (concept:KnowledgeNode {id: $cid}) "
                "MERGE (note)-[:MENTIONS]->(concept)",
                {"nid": note_id, "cid": cid},
            )
        try:
            await store_embedding(note_id, f"{title}: {excerpt[:1500]}")
        except Exception as exc:
            logger.warning("Embedding skipped for session note %s: %s", note_id, exc)
        return note_id
    except Exception as exc:
        logger.warning("Failed to persist session note: %s", exc)
        return None


# ─── Public API ──────────────────────────────────────────────────────────────


async def maybe_distill_session(
    session_id: str,
    user_id: str | None,
    *,
    force: bool = False,
) -> dict[str, Any] | None:
    """Distill the most recent slice of a chat session into the user's graph.

    Returns a dict with `{topic, nodes_created, note_id}` if anything was
    persisted, otherwise None. Safe to call after every turn — heavily
    throttled and idempotent.
    """
    if not user_id:
        return None

    _last_ts, last_count = await _read_distill_state(session_id)
    new_messages = await _read_messages_after(session_id, last_count)

    if not new_messages:
        return None
    if not force and len(new_messages) < _DISTILL_THROTTLE_TURNS:
        return None

    transcript = "\n".join(
        f"[{m['role']}] {m['content']}"
        for m in new_messages
        if (m.get("content") or "").strip()
    )
    total_count = last_count + len(new_messages)

    if len(transcript) < _MIN_TRANSCRIPT_CHARS:
        await _mark_distilled(session_id, total_count)
        return None

    relevant, topic = await _passes_relevance_gate(transcript)
    if not relevant:
        await _mark_distilled(session_id, total_count)
        logger.info("Distill skipped (low relevance): session=%s", session_id)
        return None

    try:
        ext_response = await extract_and_save(
            ExtractionRequest(
                text=transcript,
                source_ref=f"chat:{session_id}",
                hint=ContentType.UNIVERSAL,
            ),
            user_id=user_id,
            visibility="private",
        )
    except Exception as exc:
        logger.warning("Distill extraction failed: %s", exc)
        await _mark_distilled(session_id, total_count)
        return None

    # Re-query for the node IDs the extraction just produced (extract_and_save
    # returns counts only). Order by id DESC + a generous LIMIT covers it,
    # since extraction batches are small.
    rows = await run_query(
        "MATCH (n:KnowledgeNode) "
        "WHERE n.source_ref = $sref AND n.user_id = $uid AND n.type <> 'note' "
        "RETURN n.id AS id "
        "ORDER BY n.id DESC LIMIT 40",
        {"sref": f"chat:{session_id}", "uid": user_id},
    )
    concept_ids = [r["id"] for r in rows if r.get("id")]

    note_id = await _create_session_note(
        user_id=user_id,
        session_id=session_id,
        topic=topic,
        excerpt=transcript,
        concept_ids=concept_ids,
    )

    await _mark_distilled(session_id, total_count)
    logger.info(
        "Distilled session=%s topic=%r nodes=%d note=%s",
        session_id, topic, ext_response.nodes_created, note_id,
    )
    return {
        "topic": topic,
        "nodes_created": ext_response.nodes_created,
        "note_id": note_id,
    }
