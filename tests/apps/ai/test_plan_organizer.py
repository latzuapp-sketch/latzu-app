"""Tests for apps.ai.services.plan_organizer — agent-driven re-ranking of
tasks within a plan."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from apps.ai.services.plan_organizer import (
    _build_prompt,
    _fallback_order,
    _resolve_order,
    organize_plan_tasks,
    read_agent_ordered_tasks,
)

PO_MODULE = "apps.ai.services.plan_organizer"


# ─── Fixtures ──────────────────────────────────────────────────────────────


def _task(
    id_: str,
    title: str,
    *,
    task_type: str = "learn",
    status: str = "todo",
    phase_index: int = 0,
    task_index: int = 0,
    agent_order: float | None = None,
) -> dict:
    props = {
        "title": title,
        "task_type": task_type,
        "estimated_hours": 0.8,
        "phase_index": phase_index,
        "task_index": task_index,
        "status": status,
        "userId": "user-1",
        "planId": "plan-1",
    }
    if agent_order is not None:
        props["agent_order"] = agent_order
    return {"id": id_, "name": title, "props": props}


# ─── _build_prompt ─────────────────────────────────────────────────────────


class TestBuildPrompt:
    def test_includes_plan_and_blocker(self):
        prompt = _build_prompt(
            "Cálculo I", "Aprender cálculo", "no entiendo derivadas",
            [_task("t1", "Repasar límites")],
            [],
        )
        assert "Cálculo I" in prompt
        assert "Aprender cálculo" in prompt
        assert "no entiendo derivadas" in prompt
        assert "[t1]" in prompt
        assert "JSON" in prompt

    def test_no_blocker_omits_blocker_line(self):
        prompt = _build_prompt(
            "X", "Y", "", [_task("t1", "x")], [],
        )
        assert "BLOQUEO" not in prompt

    def test_includes_quiz_score_outcomes(self):
        prompt = _build_prompt(
            "X", "Y", "",
            [_task("t1", "x")],
            [{
                "outcome_type": "quiz",
                "task_title": "límites",
                "data": {"score_pct": 40},
                "completed_at": "2026-05-02T10:00:00+00:00",
            }],
        )
        assert "40%" in prompt
        assert "límites" in prompt


# ─── _resolve_order ────────────────────────────────────────────────────────


class TestResolveOrder:
    def test_matches_known_ids(self):
        tasks = [_task("t1", "a"), _task("t2", "b"), _task("t3", "c")]
        result = {"order": [
            {"task_id": "t2", "reason": "primero"},
            {"task_id": "t1", "reason": "después"},
            {"task_id": "t3", "reason": "último"},
        ]}
        ranked = _resolve_order(tasks, result)
        assert ranked is not None
        assert [r["task"]["id"] for r in ranked] == ["t2", "t1", "t3"]

    def test_unknown_ids_dropped(self):
        tasks = [_task("t1", "a"), _task("t2", "b")]
        result = {"order": [
            {"task_id": "ghost"},
            {"task_id": "t1", "reason": "x"},
        ]}
        ranked = _resolve_order(tasks, result)
        # Ghost dropped, t2 appended at the tail (preserves no-task-lost).
        assert [r["task"]["id"] for r in ranked] == ["t1", "t2"]

    def test_duplicate_ids_first_wins(self):
        tasks = [_task("t1", "a"), _task("t2", "b")]
        result = {"order": [
            {"task_id": "t1", "reason": "primero"},
            {"task_id": "t1", "reason": "duplicado"},
            {"task_id": "t2"},
        ]}
        ranked = _resolve_order(tasks, result)
        assert [r["task"]["id"] for r in ranked] == ["t1", "t2"]

    def test_missing_tasks_appended_at_tail(self):
        tasks = [_task("t1", "a"), _task("t2", "b"), _task("t3", "c")]
        result = {"order": [{"task_id": "t1"}]}
        ranked = _resolve_order(tasks, result)
        assert [r["task"]["id"] for r in ranked] == ["t1", "t2", "t3"]
        # The appended ones get empty reasons.
        assert ranked[1]["reason"] == ""

    def test_non_dict_returns_none(self):
        assert _resolve_order([], "nope") is None  # type: ignore[arg-type]

    def test_missing_order_key_returns_none(self):
        assert _resolve_order([], {"foo": "bar"}) is None


# ─── _fallback_order ───────────────────────────────────────────────────────


class TestFallbackOrder:
    def test_sorts_by_phase_then_task_index(self):
        tasks = [
            _task("t1", "a", phase_index=1, task_index=0),
            _task("t2", "b", phase_index=0, task_index=1),
            _task("t3", "c", phase_index=0, task_index=0),
        ]
        ranked = _fallback_order(tasks)
        assert [r["task"]["id"] for r in ranked] == ["t3", "t2", "t1"]

    def test_done_tasks_go_to_end(self):
        tasks = [
            _task("t1", "a", phase_index=0, task_index=0, status="done"),
            _task("t2", "b", phase_index=1, task_index=0, status="todo"),
        ]
        ranked = _fallback_order(tasks)
        assert [r["task"]["id"] for r in ranked] == ["t2", "t1"]

    def test_empty_list(self):
        assert _fallback_order([]) == []


# ─── organize_plan_tasks ───────────────────────────────────────────────────


class TestOrganizePlanTasks:
    @pytest.mark.asyncio
    async def test_missing_plan_returns_empty(self):
        with patch(f"{PO_MODULE}._read_plan_meta", new=AsyncMock(return_value=None)):
            result = await organize_plan_tasks("user-1", "missing")
        assert result == []

    @pytest.mark.asyncio
    async def test_no_tasks_returns_empty(self):
        with patch(f"{PO_MODULE}._read_plan_meta",
                   new=AsyncMock(return_value={"id": "p1", "title": "x", "goal": "y", "goal_id": ""})), \
             patch(f"{PO_MODULE}._read_plan_tasks", new=AsyncMock(return_value=[])):
            result = await organize_plan_tasks("user-1", "p1")
        assert result == []

    @pytest.mark.asyncio
    async def test_llm_pick_persists_order(self):
        plan_meta = {"id": "p1", "title": "Plan", "goal": "Meta", "goal_id": ""}
        tasks = [_task("t1", "a"), _task("t2", "b"), _task("t3", "c")]
        write_mock = AsyncMock()
        with patch(f"{PO_MODULE}._read_plan_meta", new=AsyncMock(return_value=plan_meta)), \
             patch(f"{PO_MODULE}._read_plan_tasks", new=AsyncMock(return_value=tasks)), \
             patch(f"{PO_MODULE}._read_recent_outcomes", new=AsyncMock(return_value=[])), \
             patch(f"{PO_MODULE}._read_goal_blocker", new=AsyncMock(return_value="")), \
             patch("apps.ai.services.llm.generate_json", new=AsyncMock(return_value={
                 "order": [
                     {"task_id": "t3", "reason": "primero por X"},
                     {"task_id": "t1", "reason": "luego Y"},
                     {"task_id": "t2", "reason": "después Z"},
                 ]
             })), \
             patch(f"{PO_MODULE}.run_write", new=write_mock):
            result = await organize_plan_tasks("user-1", "p1")
        assert [r["task_id"] for r in result] == ["t3", "t1", "t2"]
        # Decreasing agent_order — t3=3, t1=2, t2=1
        assert result[0]["agent_order"] > result[1]["agent_order"] > result[2]["agent_order"]
        # Three persistence writes (one per task)
        assert write_mock.await_count == 3

    @pytest.mark.asyncio
    async def test_llm_failure_uses_fallback(self):
        plan_meta = {"id": "p1", "title": "Plan", "goal": "Meta", "goal_id": ""}
        tasks = [
            _task("t1", "a", phase_index=1, task_index=0),
            _task("t2", "b", phase_index=0, task_index=0),
        ]
        with patch(f"{PO_MODULE}._read_plan_meta", new=AsyncMock(return_value=plan_meta)), \
             patch(f"{PO_MODULE}._read_plan_tasks", new=AsyncMock(return_value=tasks)), \
             patch(f"{PO_MODULE}._read_recent_outcomes", new=AsyncMock(return_value=[])), \
             patch(f"{PO_MODULE}._read_goal_blocker", new=AsyncMock(return_value="")), \
             patch("apps.ai.services.llm.generate_json",
                   new=AsyncMock(side_effect=RuntimeError("llm down"))), \
             patch(f"{PO_MODULE}.run_write", new=AsyncMock()):
            result = await organize_plan_tasks("user-1", "p1")
        # Fallback orders by phase_index — t2 first.
        assert [r["task_id"] for r in result] == ["t2", "t1"]


# ─── read_agent_ordered_tasks ──────────────────────────────────────────────


class TestReadAgentOrderedTasks:
    @pytest.mark.asyncio
    async def test_sorts_descending_by_agent_order(self):
        tasks = [
            _task("t1", "a", agent_order=1.0),
            _task("t2", "b", agent_order=3.0),
            _task("t3", "c", agent_order=2.0),
        ]
        with patch(f"{PO_MODULE}._read_plan_tasks", new=AsyncMock(return_value=tasks)):
            result = await read_agent_ordered_tasks("user-1", "p1")
        assert [r["task_id"] for r in result] == ["t2", "t3", "t1"]

    @pytest.mark.asyncio
    async def test_falls_back_to_phase_task_index(self):
        tasks = [
            _task("t1", "a", phase_index=1, task_index=0),
            _task("t2", "b", phase_index=0, task_index=1),
            _task("t3", "c", phase_index=0, task_index=0),
        ]
        with patch(f"{PO_MODULE}._read_plan_tasks", new=AsyncMock(return_value=tasks)):
            result = await read_agent_ordered_tasks("user-1", "p1")
        assert [r["task_id"] for r in result] == ["t3", "t2", "t1"]

    @pytest.mark.asyncio
    async def test_mixed_agent_order_and_unranked(self):
        """Tasks with agent_order rank ahead of those without — even if phase
        indices would put unranked ones first."""
        tasks = [
            _task("t-no-order", "unranked", phase_index=0, task_index=0),
            _task("t-ranked",   "ranked",   phase_index=5, task_index=5, agent_order=10.0),
        ]
        with patch(f"{PO_MODULE}._read_plan_tasks", new=AsyncMock(return_value=tasks)):
            result = await read_agent_ordered_tasks("user-1", "p1")
        assert result[0]["task_id"] == "t-ranked"

    @pytest.mark.asyncio
    async def test_empty_plan(self):
        with patch(f"{PO_MODULE}._read_plan_tasks", new=AsyncMock(return_value=[])):
            result = await read_agent_ordered_tasks("user-1", "p1")
        assert result == []
