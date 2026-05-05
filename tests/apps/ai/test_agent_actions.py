"""Tests for apps.ai.services.agent_actions — target route resolution and
content-ready gate for AgentAction notifications.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from apps.ai.services.agent_actions import (
    WAITING_FOR_CONTENT_DELIVER_AT,
    _content_ready_for,
    compute_target_route,
    release_deferred_for_task,
)

AA_MODULE = "apps.ai.services.agent_actions"


# ─── compute_target_route ──────────────────────────────────────────────────


class TestComputeTargetRoute:
    def test_explicit_payload_route_wins(self):
        assert compute_target_route(
            "suggestion", {"target_route": "/custom/path", "task_id": "t1"}
        ) == "/custom/path"

    def test_scheduled_event_routes_to_calendar(self):
        assert compute_target_route("scheduled_event", {}) == "/brain/calendar"

    def test_task_id_routes_to_brain_task(self):
        assert compute_target_route("nudge", {"task_id": "t-abc"}) == "/brain/tasks/t-abc"

    def test_plan_id_routes_to_brain_plans(self):
        assert compute_target_route("milestone", {"plan_id": "p-1"}) == "/brain/plans?id=p-1"

    def test_goal_id_routes_to_brain_goals(self):
        assert compute_target_route("nudge", {"goal_id": "g-1"}) == "/brain/goals?id=g-1"

    def test_session_id_routes_to_chat(self):
        assert compute_target_route(
            "reminder", {"chat_session_id": "s-1"}
        ) == "/brain/chat?session=s-1"

    def test_legacy_session_id_key(self):
        assert compute_target_route(
            "reminder", {"session_id": "s-2"}
        ) == "/brain/chat?session=s-2"

    def test_node_id_routes_to_brain(self):
        assert compute_target_route("insight", {"node_id": "n-1"}) == "/brain?id=n-1"

    def test_clarification_question_falls_to_mentor_chat(self):
        assert compute_target_route(
            "clarification_question", {}
        ) == "/brain/chat?scope=mentor"

    def test_nudge_with_no_payload_ids_falls_to_mentor_chat(self):
        assert compute_target_route("nudge", {}) == "/brain/chat?scope=mentor"

    def test_task_id_takes_precedence_over_plan_id(self):
        assert compute_target_route(
            "milestone", {"task_id": "t-1", "plan_id": "p-1"}
        ) == "/brain/tasks/t-1"

    def test_unknown_type_with_empty_payload_returns_none(self):
        assert compute_target_route("graph_mutation_xyz", {}) is None

    def test_non_dict_payload_returns_none(self):
        assert compute_target_route("nudge", "not a dict") is None  # type: ignore[arg-type]


# ─── _content_ready_for ────────────────────────────────────────────────────


class TestContentReadyFor:
    @pytest.mark.asyncio
    async def test_no_dependency_means_ready(self):
        assert await _content_ready_for({}) is True
        assert await _content_ready_for({"task_id": "t1"}) is True

    @pytest.mark.asyncio
    async def test_dependency_satisfied_means_ready(self):
        with patch(
            "apps.ai.services.study_content.task_has_content",
            new=AsyncMock(return_value=True),
        ):
            assert await _content_ready_for({"requires_content_for": "t1"}) is True

    @pytest.mark.asyncio
    async def test_dependency_unsatisfied_means_not_ready(self):
        with patch(
            "apps.ai.services.study_content.task_has_content",
            new=AsyncMock(return_value=False),
        ):
            assert await _content_ready_for({"requires_content_for": "t1"}) is False

    @pytest.mark.asyncio
    async def test_lookup_error_fails_open(self):
        with patch(
            "apps.ai.services.study_content.task_has_content",
            new=AsyncMock(side_effect=RuntimeError("db down")),
        ):
            assert await _content_ready_for({"requires_content_for": "t1"}) is True

    @pytest.mark.asyncio
    async def test_non_dict_payload_means_ready(self):
        assert await _content_ready_for("nope") is True  # type: ignore[arg-type]


# ─── release_deferred_for_task ─────────────────────────────────────────────


class TestReleaseDeferredForTask:
    @pytest.mark.asyncio
    async def test_empty_task_id_short_circuits(self):
        with patch(f"{AA_MODULE}.run_query") as q, patch(f"{AA_MODULE}.run_write") as w:
            assert await release_deferred_for_task("") == 0
            q.assert_not_called()
            w.assert_not_called()

    @pytest.mark.asyncio
    async def test_releases_only_actions_with_matching_dependency(self):
        rows = [
            {
                "id": "a1",
                "payload": '{"requires_content_for": "task-1", "task_id": "task-1"}',
            },
            {
                "id": "a2",
                "payload": '{"requires_content_for": "task-2"}',  # filtered out
            },
            {
                "id": "a3",
                "payload": '{"requires_content_for": "task-1"}',
            },
        ]
        write_mock = AsyncMock()
        with patch(f"{AA_MODULE}.run_query", new=AsyncMock(return_value=rows)), \
             patch(f"{AA_MODULE}.run_write", new=write_mock):
            released = await release_deferred_for_task("task-1")
        assert released == 2
        # Two writes — one per matching action
        assert write_mock.await_count == 2
        ids_bumped = {call.args[1]["id"] for call in write_mock.await_args_list}
        assert ids_bumped == {"a1", "a3"}

    @pytest.mark.asyncio
    async def test_skips_malformed_payload(self):
        rows = [
            {"id": "a1", "payload": "not json"},
            {"id": "a2", "payload": '{"requires_content_for": "task-1"}'},
        ]
        write_mock = AsyncMock()
        with patch(f"{AA_MODULE}.run_query", new=AsyncMock(return_value=rows)), \
             patch(f"{AA_MODULE}.run_write", new=write_mock):
            released = await release_deferred_for_task("task-1")
        assert released == 1
        assert write_mock.await_count == 1
        assert write_mock.await_args.args[1]["id"] == "a2"

    @pytest.mark.asyncio
    async def test_query_uses_waiting_sentinel(self):
        query_mock = AsyncMock(return_value=[])
        with patch(f"{AA_MODULE}.run_query", new=query_mock), \
             patch(f"{AA_MODULE}.run_write", new=AsyncMock()):
            await release_deferred_for_task("task-1")
        # The query must filter on the WAITING sentinel so it never accidentally
        # advances actions that are already scheduled at a real future time.
        params = query_mock.await_args.args[1]
        assert params["sentinel"] == WAITING_FOR_CONTENT_DELIVER_AT
        assert params["needle"] == "task-1"
