"""Mentor outreach — proactive messages from the agent into a dedicated chat
session per user.

Phase 2 of the "Hoy + tutor proactivo" build. The mentor lives in
``apps/ai/services/mentor.py`` (persona) and is currently surfaced via:

  • the bell (AgentAction notifications)
  • the user's general chat sessions (only when the user initiates a turn)

This module adds a third surface: a single, persistent ChatSession per user
called *"Mensajes de tu mentor"*. The agent posts ``role=agent`` messages to
it without any preceding user prompt — so the user can scroll the mentor's
voice as a continuous thread, separate from their own chats.

Public API
──────────

    ensure_mentor_session(user_id)         → session_id (creates if missing)
    post_mentor_message(user_id, text, …)  → {session_id, message_id}
    mark_mentor_session_read(user_id)      → bool   (zeros unread_count)

The dedicated session carries three special flags:

    is_mentor_pulse: true        — frontend pins it at the top of the chat list
    pinned:          true        — generic "do not sort by updated_at"
    unread_count:    int         — increments per agent post, cleared on read
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from core.db import run_query, run_write

logger = logging.getLogger(__name__)


MENTOR_SESSION_TITLE = "Mensajes de tu mentor"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


# ─── Session bootstrap ──────────────────────────────────────────────────────


async def ensure_mentor_session(user_id: str) -> str:
    """Return the user's dedicated mentor session id, creating it if needed.

    The session is identified by the ``is_mentor_pulse=true`` flag (one per
    user), not by title — so the user can rename it without breaking the
    pinning logic.
    """
    if not user_id:
        raise ValueError("ensure_mentor_session requires a user_id")

    rows = await run_query(
        """
        MATCH (s:ChatSession {user_id: $uid, is_mentor_pulse: true})
        RETURN s.session_id AS session_id
        ORDER BY s.created_at ASC
        LIMIT 1
        """,
        {"uid": user_id},
    )
    if rows:
        return rows[0]["session_id"]

    session_id = str(uuid.uuid4())
    now = _now_iso()
    await run_write(
        """
        CREATE (s:ChatSession {
          session_id: $sid,
          user_id: $uid,
          title: $title,
          is_mentor_pulse: true,
          pinned: true,
          unread_count: 0,
          message_count: 0,
          created_at: $now,
          updated_at: $now
        })
        """,
        {"sid": session_id, "uid": user_id, "title": MENTOR_SESSION_TITLE, "now": now},
    )
    # Link to the User node so the existing graph traversals find it.
    await run_write(
        """
        MATCH (u:User {id: $uid}), (s:ChatSession {session_id: $sid})
        MERGE (u)-[:HAS_SESSION]->(s)
        """,
        {"uid": user_id, "sid": session_id},
    )
    logger.info("Created mentor pulse session %s for user %s", session_id, user_id)
    return session_id


# ─── Posting messages ───────────────────────────────────────────────────────


async def post_mentor_message(
    user_id: str,
    text: str,
    *,
    related_action_id: str | None = None,
) -> dict[str, str]:
    """Append a ``role=agent`` ChatMessage to the user's mentor session.

    Increments ``unread_count`` so the sidebar can render a badge. The
    related ``AgentAction`` id (when present) is stored on the message so
    the chat UI can render the same typed-action buttons inline if needed.
    """
    text = (text or "").strip()
    if not text:
        return {"session_id": "", "message_id": ""}

    session_id = await ensure_mentor_session(user_id)
    message_id = str(uuid.uuid4())
    now = _now_iso()

    # Use ``assistant`` role so the existing chat UI renders it like any other
    # mentor reply. The fact that the user didn't prompt is implicit from the
    # session context (mentor pulse thread).
    await run_write(
        """
        MATCH (s:ChatSession {session_id: $sid})
        CREATE (m:ChatMessage {
          id: $mid,
          role: 'assistant',
          content: $content,
          timestamp: $now,
          related_action_id: $aid
        })
        CREATE (s)-[:HAS_MESSAGE]->(m)
        SET s.updated_at = $now,
            s.message_count = coalesce(s.message_count, 0) + 1,
            s.unread_count = coalesce(s.unread_count, 0) + 1
        """,
        {
            "sid": session_id,
            "mid": message_id,
            "content": text,
            "now": now,
            "aid": related_action_id or "",
        },
    )
    logger.info(
        "Mentor posted message %s to session %s (user=%s, related_action=%s)",
        message_id, session_id, user_id, related_action_id or "—",
    )
    return {"session_id": session_id, "message_id": message_id}


# ─── Read tracking ──────────────────────────────────────────────────────────


async def mark_mentor_session_read(user_id: str) -> bool:
    """Zero the unread_count on the user's mentor session. No-op if missing."""
    rows = await run_query(
        """
        MATCH (s:ChatSession {user_id: $uid, is_mentor_pulse: true})
        SET s.unread_count = 0, s.updated_at = $now
        RETURN s.session_id AS session_id
        """,
        {"uid": user_id, "now": _now_iso()},
    )
    return bool(rows)


async def mark_chat_session_read(session_id: str, user_id: str) -> bool:
    """Generic read-tracking: zero unread_count on any session the user owns."""
    rows = await run_query(
        """
        MATCH (s:ChatSession {session_id: $sid, user_id: $uid})
        SET s.unread_count = 0, s.updated_at = coalesce(s.updated_at, $now)
        RETURN s.session_id AS session_id
        """,
        {"sid": session_id, "uid": user_id, "now": _now_iso()},
    )
    return bool(rows)


# ─── Read helper for resolvers ──────────────────────────────────────────────


async def get_mentor_session_meta(user_id: str) -> dict[str, Any] | None:
    """Return ``{session_id, unread_count, message_count}`` or None."""
    rows = await run_query(
        """
        MATCH (s:ChatSession {user_id: $uid, is_mentor_pulse: true})
        RETURN s.session_id AS session_id,
               coalesce(s.unread_count, 0) AS unread_count,
               coalesce(s.message_count, 0) AS message_count
        ORDER BY s.created_at ASC
        LIMIT 1
        """,
        {"uid": user_id},
    )
    return rows[0] if rows else None
