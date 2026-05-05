"""Tests for apps.ai.services.next_task_agent — single next-task selection
+ deterministic energy-peak scheduling."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from apps.ai.services.next_task_agent import (
    EXISTING_BLOCK_LOOKAHEAD_HOURS,
    _build_prompt,
    _fallback_pick,
    _next_slot_at_energy_peak,
    _resolve_pick,
    pick_next_task,
)

NTA_MODULE = "apps.ai.services.next_task_agent"


# ─── Fixtures ──────────────────────────────────────────────────────────────


def _goal(id_: str, title: str, **extra) -> dict:
    return {
        "id": id_,
        "title": title,
        "status": "active",
        "plan_id": f"plan-{id_}",
        "deadline": extra.get("deadline"),
        "progress_score": extra.get("progress_score", 0.3),
        "main_blocker": extra.get("main_blocker"),
    }


def _task(id_: str, title: str, *, task_type: str = "learn", est: float = 1.0) -> dict:
    return {
        "id": id_,
        "name": title,
        "props": {
            "title": title,
            "task_type": task_type,
            "estimated_hours": est,
            "phase_index": 0,
            "task_index": 0,
            "status": "todo",
        },
    }


# ─── _build_prompt ─────────────────────────────────────────────────────────


class TestBuildPrompt:
    def test_includes_goal_blocker_and_pending_tasks(self):
        state = {
            "goals_with_tasks": [{
                "goal": _goal("g1", "Aprender cálculo", deadline="2026-08-01",
                              main_blocker="no entiendo derivadas"),
                "plan_id": "plan-g1",
                "pending_tasks": [_task("t1", "Repasar límites")],
            }],
            "energy_hour": 19,
            "outcomes": [],
            "upcoming_blocks": [],
        }
        prompt = _build_prompt(state)
        assert "Aprender cálculo" in prompt
        assert "no entiendo derivadas" in prompt
        assert "[t1]" in prompt
        assert "Repasar límites" in prompt
        assert "JSON" in prompt

    def test_includes_outcome_quiz_score(self):
        state = {
            "goals_with_tasks": [{
                "goal": _goal("g1", "x"),
                "plan_id": "plan-g1",
                "pending_tasks": [_task("t1", "y")],
            }],
            "energy_hour": 19,
            "outcomes": [{
                "outcome_type": "quiz",
                "task_title": "límites",
                "data": {"score_pct": 40},
                "completed_at": "2026-05-02T10:00:00+00:00",
            }],
            "upcoming_blocks": [],
        }
        prompt = _build_prompt(state)
        assert "40%" in prompt
        assert "límites" in prompt


# ─── _resolve_pick ─────────────────────────────────────────────────────────


class TestResolvePick:
    def test_matches_known_task_id(self):
        state = {
            "goals_with_tasks": [{
                "goal": _goal("g1", "x"),
                "plan_id": "plan-g1",
                "pending_tasks": [_task("t1", "a"), _task("t2", "b")],
            }]
        }
        pick = _resolve_pick(state, {"task_id": "t2", "reason": "porque sí"})
        assert pick is not None
        assert pick["task"]["id"] == "t2"
        assert pick["reason"] == "porque sí"
        assert pick["fallback"] is False

    def test_unknown_task_id_returns_none(self):
        state = {"goals_with_tasks": [{"goal": _goal("g1", "x"),
                                        "plan_id": "plan-g1",
                                        "pending_tasks": [_task("t1", "a")]}]}
        assert _resolve_pick(state, {"task_id": "ghost"}) is None

    def test_missing_task_id_returns_none(self):
        assert _resolve_pick({"goals_with_tasks": []}, {"reason": "x"}) is None

    def test_non_dict_returns_none(self):
        assert _resolve_pick({"goals_with_tasks": []}, "nope") is None  # type: ignore[arg-type]


# ─── _fallback_pick ────────────────────────────────────────────────────────


class TestFallbackPick:
    def test_picks_goal_with_soonest_deadline(self):
        state = {"goals_with_tasks": [
            {"goal": _goal("g1", "Late",  deadline="2027-12-31"),
             "plan_id": "plan-g1", "pending_tasks": [_task("t1", "x")]},
            {"goal": _goal("g2", "Soon",  deadline="2026-06-01"),
             "plan_id": "plan-g2", "pending_tasks": [_task("t2", "y")]},
        ]}
        pick = _fallback_pick(state)
        assert pick is not None
        assert pick["goal"]["id"] == "g2"
        assert pick["task"]["id"] == "t2"
        assert pick["fallback"] is True

    def test_no_goals_returns_none(self):
        assert _fallback_pick({"goals_with_tasks": []}) is None

    def test_goal_without_deadline_sorts_last(self):
        state = {"goals_with_tasks": [
            {"goal": _goal("g1", "No deadline"),
             "plan_id": "plan-g1", "pending_tasks": [_task("t1", "x")]},
            {"goal": _goal("g2", "Has deadline", deadline="2026-06-01"),
             "plan_id": "plan-g2", "pending_tasks": [_task("t2", "y")]},
        ]}
        pick = _fallback_pick(state)
        assert pick["goal"]["id"] == "g2"


# ─── _next_slot_at_energy_peak ─────────────────────────────────────────────


class TestNextSlotAtEnergyPeak:
    def test_peak_in_future_returns_today_peak(self):
        now = datetime(2026, 5, 4, 10, 0, tzinfo=UTC)  # 10am
        slot = _next_slot_at_energy_peak(
            energy_hour=19, booked_iso_starts=[], duration_minutes=50, now=now
        )
        assert slot == datetime(2026, 5, 4, 19, 0, tzinfo=UTC)

    def test_peak_already_passed_jumps_to_tomorrow(self):
        now = datetime(2026, 5, 4, 20, 0, tzinfo=UTC)  # 8pm, past peak
        slot = _next_slot_at_energy_peak(
            energy_hour=19, booked_iso_starts=[], duration_minutes=50, now=now
        )
        assert slot == datetime(2026, 5, 5, 19, 0, tzinfo=UTC)

    def test_conflict_advances_one_hour(self):
        now = datetime(2026, 5, 4, 10, 0, tzinfo=UTC)
        slot = _next_slot_at_energy_peak(
            energy_hour=19,
            booked_iso_starts=["2026-05-04T19:00:00+00:00"],
            duration_minutes=50,
            now=now,
        )
        assert slot == datetime(2026, 5, 4, 20, 0, tzinfo=UTC)

    def test_late_evening_conflict_jumps_to_tomorrow_peak(self):
        now = datetime(2026, 5, 4, 10, 0, tzinfo=UTC)
        # Block every hour from 19:00 through 22:00 on the 4th
        booked = [
            f"2026-05-04T{h:02d}:00:00+00:00" for h in (19, 20, 21, 22)
        ]
        slot = _next_slot_at_energy_peak(
            energy_hour=19, booked_iso_starts=booked,
            duration_minutes=50, now=now,
        )
        assert slot == datetime(2026, 5, 5, 19, 0, tzinfo=UTC)


# ─── pick_next_task ────────────────────────────────────────────────────────


class TestPickNextTask:
    @pytest.mark.asyncio
    async def test_no_user_id_returns_none(self):
        assert await pick_next_task("") is None

    @pytest.mark.asyncio
    async def test_no_active_goals_returns_none(self):
        with patch(
            f"{NTA_MODULE}._read_state",
            new=AsyncMock(return_value={
                "goals_with_tasks": [],
                "energy_hour": 19,
                "outcomes": [],
                "upcoming_blocks": [],
            }),
        ):
            assert await pick_next_task("user-1") is None

    @pytest.mark.asyncio
    async def test_llm_pick_routes_to_recommendation(self):
        state = {
            "goals_with_tasks": [{
                "goal": _goal("g1", "Aprender cálculo"),
                "plan_id": "plan-g1",
                "pending_tasks": [_task("t1", "Límites"), _task("t2", "Derivadas")],
            }],
            "energy_hour": 19,
            "outcomes": [],
            "upcoming_blocks": [],
        }
        scheduled_event = {
            "id": "ev-99",
            "scheduled_at": "2026-05-04T19:00:00+00:00",
        }
        with patch(f"{NTA_MODULE}._read_state", new=AsyncMock(return_value=state)), \
             patch(f"apps.ai.services.llm.generate_json",
                   new=AsyncMock(return_value={"task_id": "t2", "reason": "Atacar derivadas primero"})), \
             patch(f"{NTA_MODULE}._existing_block_for_task",
                   new=AsyncMock(return_value=None)), \
             patch("apps.ai.services.scheduler.schedule_event",
                   new=AsyncMock(return_value=scheduled_event)):
            result = await pick_next_task("user-1")
        assert result is not None
        assert result["task_id"] == "t2"
        assert result["task_title"] == "Derivadas"
        assert result["reason"] == "Atacar derivadas primero"
        assert result["scheduled_event_id"] == "ev-99"
        assert result["fallback_used"] is False

    @pytest.mark.asyncio
    async def test_llm_failure_uses_fallback(self):
        state = {
            "goals_with_tasks": [{
                "goal": _goal("g1", "x", deadline="2026-06-01"),
                "plan_id": "plan-g1",
                "pending_tasks": [_task("t1", "a")],
            }],
            "energy_hour": 19,
            "outcomes": [],
            "upcoming_blocks": [],
        }
        with patch(f"{NTA_MODULE}._read_state", new=AsyncMock(return_value=state)), \
             patch(f"apps.ai.services.llm.generate_json",
                   new=AsyncMock(side_effect=RuntimeError("llm down"))), \
             patch(f"{NTA_MODULE}._existing_block_for_task",
                   new=AsyncMock(return_value=None)), \
             patch("apps.ai.services.scheduler.schedule_event",
                   new=AsyncMock(return_value={"id": "ev-1", "scheduled_at": "2026-05-04T19:00:00+00:00"})):
            result = await pick_next_task("user-1")
        assert result is not None
        assert result["task_id"] == "t1"
        assert result["fallback_used"] is True

    @pytest.mark.asyncio
    async def test_existing_block_is_reused_not_double_booked(self):
        state = {
            "goals_with_tasks": [{
                "goal": _goal("g1", "x"),
                "plan_id": "plan-g1",
                "pending_tasks": [_task("t1", "a")],
            }],
            "energy_hour": 19,
            "outcomes": [],
            "upcoming_blocks": [],
        }
        existing = {
            "id": "ev-existing",
            "scheduled_at": "2026-05-04T19:00:00+00:00",
            "duration_minutes": 60,
        }
        schedule_mock = AsyncMock()
        with patch(f"{NTA_MODULE}._read_state", new=AsyncMock(return_value=state)), \
             patch(f"apps.ai.services.llm.generate_json",
                   new=AsyncMock(return_value={"task_id": "t1", "reason": "x"})), \
             patch(f"{NTA_MODULE}._existing_block_for_task",
                   new=AsyncMock(return_value=existing)), \
             patch("apps.ai.services.scheduler.schedule_event", new=schedule_mock):
            result = await pick_next_task("user-1")
        assert result["scheduled_event_id"] == "ev-existing"
        assert result["duration_minutes"] == 60
        schedule_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_schedule_false_skips_calendar_booking(self):
        state = {
            "goals_with_tasks": [{
                "goal": _goal("g1", "x"),
                "plan_id": "plan-g1",
                "pending_tasks": [_task("t1", "a")],
            }],
            "energy_hour": 19,
            "outcomes": [],
            "upcoming_blocks": [],
        }
        schedule_mock = AsyncMock()
        with patch(f"{NTA_MODULE}._read_state", new=AsyncMock(return_value=state)), \
             patch(f"apps.ai.services.llm.generate_json",
                   new=AsyncMock(return_value={"task_id": "t1", "reason": "x"})), \
             patch(f"{NTA_MODULE}._existing_block_for_task",
                   new=AsyncMock(return_value=None)), \
             patch("apps.ai.services.scheduler.schedule_event", new=schedule_mock):
            result = await pick_next_task("user-1", schedule=False)
        assert result["scheduled_event_id"] is None
        assert result["scheduled_at"] is None
        schedule_mock.assert_not_called()


# ─── Module-level guard ────────────────────────────────────────────────────


def test_lookahead_constant_is_24h():
    """Regression guard — the bell deduplication relies on this matching the
    same window the priority agent uses."""
    assert EXISTING_BLOCK_LOOKAHEAD_HOURS == 24
