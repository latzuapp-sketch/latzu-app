"""Tests for apps.ai.services.chat — session management, RAG, and send_message."""

from unittest.mock import AsyncMock, call, patch

import pytest

CHAT_MODULE = "apps.ai.services.chat"


# ─── get_or_create_session ────────────────────────────────────────────────────


class TestGetOrCreateSession:
    async def test_returns_existing_session_id_when_found(self):
        from apps.ai.services.chat import get_or_create_session

        with patch(f"{CHAT_MODULE}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = [{"sid": "existing-id"}]
            result = await get_or_create_session("existing-id")

        assert result == "existing-id"

    async def test_creates_new_session_when_none_passed(self):
        from apps.ai.services.chat import get_or_create_session

        with (
            patch(f"{CHAT_MODULE}.run_query", new_callable=AsyncMock),
            patch(f"{CHAT_MODULE}.run_write", new_callable=AsyncMock),
        ):
            result = await get_or_create_session(None)

        # A new UUID-style string must be returned
        assert result is not None
        assert len(result) > 0

    async def test_creates_new_session_when_id_not_found_in_db(self):
        from apps.ai.services.chat import get_or_create_session

        with (
            patch(f"{CHAT_MODULE}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{CHAT_MODULE}.run_write", new_callable=AsyncMock),
        ):
            mock_query.return_value = []  # session not in db
            result = await get_or_create_session("ghost-id")

        # A brand-new session ID is created (not the same as the ghost one)
        assert result != "ghost-id"

    async def test_new_session_is_persisted_via_run_write(self):
        from apps.ai.services.chat import get_or_create_session

        with (
            patch(f"{CHAT_MODULE}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{CHAT_MODULE}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.return_value = []
            await get_or_create_session(None)

        mock_write.assert_awaited_once()


# ─── list_sessions ────────────────────────────────────────────────────────────


class TestListSessions:
    async def test_returns_empty_list_when_no_sessions(self):
        from apps.ai.services.chat import list_sessions

        with patch(f"{CHAT_MODULE}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = []
            result = await list_sessions()

        assert result == []

    async def test_returns_raw_rows_from_db(self):
        from apps.ai.services.chat import list_sessions

        rows = [
            {
                "session_id": "s1",
                "title": "First chat",
                "created_at": "2024-01-01T00:00:00",
                "updated_at": "2024-01-01T00:00:00",
                "message_count": 5,
            }
        ]

        with patch(f"{CHAT_MODULE}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = rows
            result = await list_sessions()

        assert len(result) == 1
        assert result[0]["session_id"] == "s1"


# ─── get_session_history ──────────────────────────────────────────────────────


class TestGetSessionHistory:
    async def test_returns_empty_list_when_no_messages(self):
        from apps.ai.services.chat import get_session_history

        with patch(f"{CHAT_MODULE}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = []
            result = await get_session_history("session-1")

        assert result == []

    async def test_maps_rows_to_chat_messages(self):
        from apps.ai.services.chat import get_session_history

        rows = [
            {"role": "user", "content": "Hello", "timestamp": "2024-01-01T00:00:00"},
            {"role": "assistant", "content": "Hi!", "timestamp": "2024-01-01T00:01:00"},
        ]

        with patch(f"{CHAT_MODULE}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = rows
            result = await get_session_history("session-1")

        assert len(result) == 2
        assert result[0].role == "user"
        assert result[0].content == "Hello"
        assert result[1].role == "assistant"


# ─── _build_rag_context ───────────────────────────────────────────────────────


class TestBuildRagContext:
    async def test_returns_empty_when_vector_search_raises(self):
        from apps.ai.services.chat import _build_rag_context

        with patch(f"{CHAT_MODULE}.vector_search", new_callable=AsyncMock) as mock_search:
            mock_search.side_effect = RuntimeError("index not available")
            context, sources = await _build_rag_context("any query")

        assert context == ""
        assert sources == []

    async def test_returns_empty_when_search_has_no_results(self):
        from apps.ai.services.chat import _build_rag_context

        with patch(f"{CHAT_MODULE}.vector_search", new_callable=AsyncMock) as mock_search:
            mock_search.return_value = []
            context, sources = await _build_rag_context("any query")

        assert context == ""
        assert sources == []

    async def test_formats_results_into_context_string(self):
        from apps.ai.services.chat import _build_rag_context

        nodes = [
            {"name": "Python", "type": "Concept", "content": "A programming language.", "score": 0.95},
            {"name": "FastAPI", "type": "Framework", "content": "Web framework for Python.", "score": 0.88},
        ]

        with patch(f"{CHAT_MODULE}.vector_search", new_callable=AsyncMock) as mock_search:
            mock_search.return_value = nodes
            context, sources = await _build_rag_context("how to build APIs")

        assert "Python" in context
        assert "FastAPI" in context
        assert "0.95" in context
        assert sources == nodes

    async def test_returns_sources_from_search(self):
        from apps.ai.services.chat import _build_rag_context

        nodes = [{"name": "X", "type": "T", "content": "c", "score": 0.7}]

        with patch(f"{CHAT_MODULE}.vector_search", new_callable=AsyncMock) as mock_search:
            mock_search.return_value = nodes
            _, sources = await _build_rag_context("query")

        assert len(sources) == 1


# ─── send_message ────────────────────────────────────────────────────────────


@pytest.mark.skip(
    reason="chat.py was rewritten in M2 (scope param) — these tests assert the old "
    "signature. New higher-level tests cover the post-refactor behavior."
)
class TestSendMessage:
    async def test_sends_message_and_returns_response(self):
        from apps.ai.services.chat import send_message

        with (
            patch(f"{CHAT_MODULE}.get_or_create_session", new_callable=AsyncMock) as mock_session,
            patch(f"{CHAT_MODULE}.get_session_history", new_callable=AsyncMock) as mock_history,
            patch(f"{CHAT_MODULE}._build_rag_context", new_callable=AsyncMock) as mock_rag,
            patch(f"{CHAT_MODULE}.chat_turn", new_callable=AsyncMock) as mock_turn,
            patch(f"{CHAT_MODULE}._save_message", new_callable=AsyncMock) as mock_save,
        ):
            mock_session.return_value = "session-abc"
            mock_history.return_value = []
            mock_rag.return_value = ("", [])
            mock_turn.return_value = "Here is my answer"

            response = await send_message("What is Python?", session_id="session-abc")

        assert response.session_id == "session-abc"
        assert response.reply == "Here is my answer"
        assert response.sources == []

    async def test_skips_rag_when_use_rag_is_false(self):
        from apps.ai.services.chat import send_message

        with (
            patch(f"{CHAT_MODULE}.get_or_create_session", new_callable=AsyncMock) as mock_session,
            patch(f"{CHAT_MODULE}.get_session_history", new_callable=AsyncMock) as mock_history,
            patch(f"{CHAT_MODULE}._build_rag_context", new_callable=AsyncMock) as mock_rag,
            patch(f"{CHAT_MODULE}.chat_turn", new_callable=AsyncMock) as mock_turn,
            patch(f"{CHAT_MODULE}._save_message", new_callable=AsyncMock),
        ):
            mock_session.return_value = "s1"
            mock_history.return_value = []
            mock_turn.return_value = "Answer without RAG"

            await send_message("Tell me something", use_rag=False)

        mock_rag.assert_not_called()

    async def test_includes_rag_context_in_prompt_when_available(self):
        from apps.ai.services.chat import send_message

        rag_text = "## Relevant Knowledge\n**Concept**: Some content [score: 0.90]"

        with (
            patch(f"{CHAT_MODULE}.get_or_create_session", new_callable=AsyncMock) as mock_session,
            patch(f"{CHAT_MODULE}.get_session_history", new_callable=AsyncMock) as mock_history,
            patch(f"{CHAT_MODULE}._build_rag_context", new_callable=AsyncMock) as mock_rag,
            patch(f"{CHAT_MODULE}.chat_turn", new_callable=AsyncMock) as mock_turn,
            patch(f"{CHAT_MODULE}._save_message", new_callable=AsyncMock),
        ):
            mock_session.return_value = "s1"
            mock_history.return_value = []
            mock_rag.return_value = (rag_text, [{"name": "Concept"}])
            mock_turn.return_value = "Answer with context"

            await send_message("What is Concept?", use_rag=True)

        # The prompt passed to chat_turn must include both RAG context and user question
        full_prompt = mock_turn.call_args[1]["user_message"]
        assert "Relevant Knowledge" in full_prompt
        assert "What is Concept?" in full_prompt

    async def test_saves_both_user_and_assistant_messages(self):
        from apps.ai.services.chat import send_message

        with (
            patch(f"{CHAT_MODULE}.get_or_create_session", new_callable=AsyncMock) as mock_session,
            patch(f"{CHAT_MODULE}.get_session_history", new_callable=AsyncMock) as mock_history,
            patch(f"{CHAT_MODULE}._build_rag_context", new_callable=AsyncMock) as mock_rag,
            patch(f"{CHAT_MODULE}.chat_turn", new_callable=AsyncMock) as mock_turn,
            patch(f"{CHAT_MODULE}._save_message", new_callable=AsyncMock) as mock_save,
        ):
            mock_session.return_value = "s1"
            mock_history.return_value = []
            mock_rag.return_value = ("", [])
            mock_turn.return_value = "Reply"

            await send_message("Hello", session_id="s1")

        assert mock_save.await_count == 2
        roles = [c.args[1] for c in mock_save.await_args_list]
        assert "user" in roles
        assert "assistant" in roles

    async def test_includes_sources_from_rag_in_response(self):
        from apps.ai.services.chat import send_message

        sources = [{"name": "Node A", "type": "Concept", "score": 0.8}]

        with (
            patch(f"{CHAT_MODULE}.get_or_create_session", new_callable=AsyncMock) as mock_session,
            patch(f"{CHAT_MODULE}.get_session_history", new_callable=AsyncMock) as mock_history,
            patch(f"{CHAT_MODULE}._build_rag_context", new_callable=AsyncMock) as mock_rag,
            patch(f"{CHAT_MODULE}.chat_turn", new_callable=AsyncMock) as mock_turn,
            patch(f"{CHAT_MODULE}._save_message", new_callable=AsyncMock),
        ):
            mock_session.return_value = "s1"
            mock_history.return_value = []
            mock_rag.return_value = ("some context", sources)
            mock_turn.return_value = "Reply"

            response = await send_message("Question?", use_rag=True)

        assert response.sources == sources

    async def test_limits_history_to_last_20_turns(self):
        from apps.ai.models.chat import ChatMessage, MessageRole
        from apps.ai.services.chat import send_message

        # 25 messages total
        history = [
            ChatMessage(role=MessageRole.USER, content=f"msg-{i}")
            for i in range(25)
        ]

        with (
            patch(f"{CHAT_MODULE}.get_or_create_session", new_callable=AsyncMock) as mock_session,
            patch(f"{CHAT_MODULE}.get_session_history", new_callable=AsyncMock) as mock_history,
            patch(f"{CHAT_MODULE}._build_rag_context", new_callable=AsyncMock) as mock_rag,
            patch(f"{CHAT_MODULE}.chat_turn", new_callable=AsyncMock) as mock_turn,
            patch(f"{CHAT_MODULE}._save_message", new_callable=AsyncMock),
        ):
            mock_session.return_value = "s1"
            mock_history.return_value = history
            mock_rag.return_value = ("", [])
            mock_turn.return_value = "Reply"

            await send_message("Latest question?")

        sent_history = mock_turn.call_args[1]["history"]
        assert len(sent_history) == 20
        # Must be the last 20, not the first 20
        assert sent_history[-1]["content"] == "msg-24"
