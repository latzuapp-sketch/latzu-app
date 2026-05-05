"""Tests for apps.ai.services.mentor_outreach — proactive mentor messages
landing in the dedicated *Mensajes de tu mentor* chat session.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from apps.ai.services.mentor_outreach import (
    MENTOR_SESSION_TITLE,
    ensure_mentor_session,
    get_mentor_session_meta,
    mark_chat_session_read,
    mark_mentor_session_read,
    post_mentor_message,
)

MO_MODULE = "apps.ai.services.mentor_outreach"


# ─── ensure_mentor_session ─────────────────────────────────────────────────


class TestEnsureMentorSession:
    @pytest.mark.asyncio
    async def test_returns_existing_session(self):
        with patch(
            f"{MO_MODULE}.run_query",
            new=AsyncMock(return_value=[{"session_id": "existing-1"}]),
        ), patch(f"{MO_MODULE}.run_write", new=AsyncMock()) as write_mock:
            sid = await ensure_mentor_session("user-1")
        assert sid == "existing-1"
        write_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_creates_session_when_missing(self):
        with patch(
            f"{MO_MODULE}.run_query",
            new=AsyncMock(return_value=[]),
        ), patch(f"{MO_MODULE}.run_write", new=AsyncMock()) as write_mock:
            sid = await ensure_mentor_session("user-1")
        assert sid  # uuid string
        # Two writes: CREATE the session, MERGE the User relationship
        assert write_mock.await_count == 2
        params = write_mock.await_args_list[0].args[1]
        assert params["uid"] == "user-1"
        assert params["title"] == MENTOR_SESSION_TITLE
        assert params["sid"] == sid

    @pytest.mark.asyncio
    async def test_empty_user_id_raises(self):
        with pytest.raises(ValueError):
            await ensure_mentor_session("")


# ─── post_mentor_message ───────────────────────────────────────────────────


class TestPostMentorMessage:
    @pytest.mark.asyncio
    async def test_posts_message_and_returns_ids(self):
        with patch(
            f"{MO_MODULE}.ensure_mentor_session",
            new=AsyncMock(return_value="session-99"),
        ), patch(f"{MO_MODULE}.run_write", new=AsyncMock()) as write_mock:
            result = await post_mentor_message(
                "user-1", "Tu próxima lección está lista", related_action_id="act-7"
            )
        assert result["session_id"] == "session-99"
        assert result["message_id"]
        write_mock.assert_awaited_once()
        params = write_mock.await_args.args[1]
        assert params["sid"] == "session-99"
        assert params["content"] == "Tu próxima lección está lista"
        assert params["aid"] == "act-7"

    @pytest.mark.asyncio
    async def test_writes_assistant_role_for_ui_compat(self):
        """Frontend MessageBubble renders ``assistant`` like a normal mentor
        reply — using ``agent`` would fall to a fallback. Lock the role in."""
        with patch(
            f"{MO_MODULE}.ensure_mentor_session",
            new=AsyncMock(return_value="session-99"),
        ), patch(f"{MO_MODULE}.run_write", new=AsyncMock()) as write_mock:
            await post_mentor_message("user-1", "hola")
        cypher = write_mock.await_args.args[0]
        assert "role: 'assistant'" in cypher

    @pytest.mark.asyncio
    async def test_increments_unread_and_message_count(self):
        with patch(
            f"{MO_MODULE}.ensure_mentor_session",
            new=AsyncMock(return_value="session-99"),
        ), patch(f"{MO_MODULE}.run_write", new=AsyncMock()) as write_mock:
            await post_mentor_message("user-1", "hola")
        cypher = write_mock.await_args.args[0]
        assert "s.unread_count = coalesce(s.unread_count, 0) + 1" in cypher
        assert "s.message_count = coalesce(s.message_count, 0) + 1" in cypher

    @pytest.mark.asyncio
    async def test_blank_text_is_no_op(self):
        with patch(f"{MO_MODULE}.ensure_mentor_session", new=AsyncMock()) as ensure_mock, \
             patch(f"{MO_MODULE}.run_write", new=AsyncMock()) as write_mock:
            result = await post_mentor_message("user-1", "   ")
        assert result == {"session_id": "", "message_id": ""}
        ensure_mock.assert_not_called()
        write_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_related_action_stored_as_empty_string(self):
        with patch(
            f"{MO_MODULE}.ensure_mentor_session",
            new=AsyncMock(return_value="s1"),
        ), patch(f"{MO_MODULE}.run_write", new=AsyncMock()) as write_mock:
            await post_mentor_message("user-1", "hi")
        assert write_mock.await_args.args[1]["aid"] == ""


# ─── mark_*_session_read ───────────────────────────────────────────────────


class TestMarkRead:
    @pytest.mark.asyncio
    async def test_mark_mentor_session_read_returns_true_on_match(self):
        with patch(
            f"{MO_MODULE}.run_query",
            new=AsyncMock(return_value=[{"session_id": "s1"}]),
        ):
            assert await mark_mentor_session_read("user-1") is True

    @pytest.mark.asyncio
    async def test_mark_mentor_session_read_returns_false_when_absent(self):
        with patch(f"{MO_MODULE}.run_query", new=AsyncMock(return_value=[])):
            assert await mark_mentor_session_read("user-1") is False

    @pytest.mark.asyncio
    async def test_mark_chat_session_read_scopes_to_owner(self):
        query_mock = AsyncMock(return_value=[{"session_id": "s1"}])
        with patch(f"{MO_MODULE}.run_query", new=query_mock):
            ok = await mark_chat_session_read("s1", "user-1")
        assert ok is True
        params = query_mock.await_args.args[1]
        assert params["sid"] == "s1"
        assert params["uid"] == "user-1"


# ─── get_mentor_session_meta ───────────────────────────────────────────────


class TestGetMentorSessionMeta:
    @pytest.mark.asyncio
    async def test_returns_meta_when_session_exists(self):
        with patch(
            f"{MO_MODULE}.run_query",
            new=AsyncMock(
                return_value=[
                    {"session_id": "s1", "unread_count": 3, "message_count": 12}
                ]
            ),
        ):
            meta = await get_mentor_session_meta("user-1")
        assert meta == {"session_id": "s1", "unread_count": 3, "message_count": 12}

    @pytest.mark.asyncio
    async def test_returns_none_when_missing(self):
        with patch(f"{MO_MODULE}.run_query", new=AsyncMock(return_value=[])):
            assert await get_mentor_session_meta("user-1") is None
