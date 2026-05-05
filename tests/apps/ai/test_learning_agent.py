"""Tests for apps.ai.services.learning_agent — deterministic timeboxing.

Strategy: stub `goal_engine.get_goal`, `_read_plan_tasks`, `_read_user_energy_hour`,
and `scheduler.schedule_event` so we can assert the exact placement decisions
the agent makes against synthetic plan inputs.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

LA_MODULE = "apps.ai.services.learning_agent"


# ─── Helpers ───────────────────────────────────────────────────────────────


def _task(
    name: str,
    *,
    task_type: str = "learn",
    estimated_hours: float = 1.0,
    phase_index: int = 0,
    task_index: int = 0,
    description: str = "",
) -> dict:
    return {
        "id": f"task-{phase_index}-{task_index}",
        "name": name,
        "props": {
            "task_type": task_type,
            "estimated_hours": estimated_hours,
            "phase_index": phase_index,
            "task_index": task_index,
            "description": description,
        },
    }


@pytest.fixture
def mock_get_goal():
    with patch(f"{LA_MODULE}.__getattr__", create=True):
        pass
    # goal_engine.get_goal is imported lazily inside the function — we patch
    # the lookup at the apps.ai.services.goal_engine namespace.
    with patch("apps.ai.services.goal_engine.get_goal", new_callable=AsyncMock) as m:
        yield m


@pytest.fixture
def mock_read_tasks():
    with patch(f"{LA_MODULE}._read_plan_tasks", new_callable=AsyncMock) as m:
        yield m


@pytest.fixture
def mock_energy():
    """Always 19:00 (evening)."""
    with patch(f"{LA_MODULE}._read_user_energy_hour", new_callable=AsyncMock) as m:
        m.return_value = 19
        yield m


@pytest.fixture
def mock_schedule():
    """Each call returns a fake event echoing its inputs."""
    counter = {"i": 0}

    async def _fake(**kwargs):
        counter["i"] += 1
        return {
            "id": f"e{counter['i']}",
            "user_id": kwargs["user_id"],
            "kind": kwargs["kind"],
            "title": kwargs["title"],
            "description": kwargs.get("description", ""),
            "scheduled_at": kwargs["when_iso"],
            "duration_minutes": kwargs.get("duration_minutes"),
            "reminder_minutes_before": None,
            "status": "pending",
            "created_by": kwargs.get("created_by", "agent"),
            "related_target_id": kwargs.get("related_target_id"),
            "snoozed_count": 0,
            "channels": [],
            "delivered_via": {},
            "created_at": "2026-05-04T00:00:00+00:00",
            "updated_at": "2026-05-04T00:00:00+00:00",
            "delivered_at": None,
        }

    with patch(f"{LA_MODULE}.scheduler.schedule_event", side_effect=_fake) as m:
        yield m


@pytest.fixture
def mock_clear():
    """Skip the previous-schedule clear so each test runs deterministically."""
    with patch(f"{LA_MODULE}.clear_existing_schedule", new_callable=AsyncMock) as m:
        m.return_value = 0
        yield m


# ─── Pure helpers ──────────────────────────────────────────────────────────


class TestSessionsPerWeek:
    @pytest.mark.parametrize(
        "hours,expected",
        [(1, 2), (2, 2), (3, 3), (5, 3), (6, 4), (8, 4), (10, 5), (40, 5)],
    )
    def test_table(self, hours, expected):
        from apps.ai.services.learning_agent import _sessions_per_week

        assert _sessions_per_week(hours) == expected


class TestPickSessionWeekdays:
    def test_two_sessions_picks_mon_wed(self):
        from apps.ai.services.learning_agent import _pick_session_weekdays
        # python weekday(): Mon=0, Wed=2
        assert _pick_session_weekdays(2) == {0, 2}

    def test_three_sessions_picks_mon_wed_fri(self):
        from apps.ai.services.learning_agent import _pick_session_weekdays
        assert _pick_session_weekdays(3) == {0, 2, 4}

    def test_five_sessions_covers_weekdays(self):
        from apps.ai.services.learning_agent import _pick_session_weekdays
        # 5 sessions = Mon, Wed, Fri, Tue, Thu
        assert _pick_session_weekdays(5) == {0, 1, 2, 3, 4}


class TestNextSessionSlot:
    def test_advances_to_next_allowed_weekday(self):
        from apps.ai.services.learning_agent import _next_session_slot

        # Tuesday afternoon, weekdays = {Mon=0, Wed=2}
        cursor = datetime(2026, 5, 5, 15, 0, tzinfo=UTC)  # Tue
        slot = _next_session_slot(cursor, {0, 2}, 19)
        assert slot.weekday() == 2  # Wednesday
        assert slot.hour == 19
        assert slot > cursor

    def test_returns_strictly_after_cursor_when_same_weekday(self):
        from apps.ai.services.learning_agent import _next_session_slot

        # Wednesday 8pm, weekdays = {Wed=2}, energy=19. The 19:00 of today
        # is already past, so it must roll to next Wednesday.
        cursor = datetime(2026, 5, 6, 20, 0, tzinfo=UTC)  # Wed 20:00
        slot = _next_session_slot(cursor, {2}, 19)
        assert slot.weekday() == 2
        assert slot > cursor
        # +7 days expected
        assert (slot - cursor).days == 6  # Wed→Wed = 7 days but at 19:00 not 20:00


class TestBlockMinutes:
    def test_uses_default_when_estimate_missing(self):
        from apps.ai.services.learning_agent import _block_minutes, DEFAULT_BLOCK_MIN

        assert _block_minutes(None, "study_session") == DEFAULT_BLOCK_MIN["study_session"]

    def test_uses_default_for_unknown_kind(self):
        from apps.ai.services.learning_agent import _block_minutes

        # Unknown kind → 50 (study_session default)
        assert _block_minutes(None, "weird-kind") == 50

    def test_clamps_below_min(self):
        from apps.ai.services.learning_agent import _block_minutes, MIN_BLOCK_MIN

        assert _block_minutes(0.1, "focus_block") == MIN_BLOCK_MIN

    def test_clamps_above_max(self):
        from apps.ai.services.learning_agent import _block_minutes, MAX_BLOCK_MIN

        assert _block_minutes(10.0, "focus_block") == MAX_BLOCK_MIN

    def test_converts_hours_to_minutes(self):
        from apps.ai.services.learning_agent import _block_minutes

        assert _block_minutes(1.5, "focus_block") == 90

    def test_invalid_estimate_falls_back_to_default(self):
        from apps.ai.services.learning_agent import _block_minutes, DEFAULT_BLOCK_MIN

        assert _block_minutes("not-a-number", "review_session") == DEFAULT_BLOCK_MIN["review_session"]


class TestKindForTask:
    @pytest.mark.parametrize(
        "task_type,expected_kind",
        [
            ("learn", "study_session"),
            ("practice", "focus_block"),
            ("review", "review_session"),
            ("build", "focus_block"),
            ("read", "study_session"),
            ("quiz", "study_session"),
            ("unknown", "study_session"),  # default
            ("", "study_session"),
        ],
    )
    def test_mapping(self, task_type, expected_kind):
        from apps.ai.services.learning_agent import _kind_for_task

        assert _kind_for_task({"task_type": task_type}, 0) == expected_kind


# ─── _read_plan_tasks ─────────────────────────────────────────────────────


class TestReadPlanTasks:
    async def test_orders_by_phase_then_task_index(self):
        from apps.ai.services.learning_agent import _read_plan_tasks

        rows = [
            {"id": "t3", "name": "C", "props": json.dumps({"phase_index": 1, "task_index": 0})},
            {"id": "t1", "name": "A", "props": json.dumps({"phase_index": 0, "task_index": 0})},
            {"id": "t2", "name": "B", "props": json.dumps({"phase_index": 0, "task_index": 1})},
        ]
        with patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q:
            q.return_value = rows
            tasks = await _read_plan_tasks("u1", "plan-1")

        assert [t["name"] for t in tasks] == ["A", "B", "C"]

    async def test_filters_by_plan_id_via_substring(self):
        from apps.ai.services.learning_agent import _read_plan_tasks

        with patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q:
            q.return_value = []
            await _read_plan_tasks("u1", "plan-7")

        params = q.call_args.args[1]
        assert "plan-7" in params["needle"]
        assert params["uid"] == "u1"

    async def test_handles_malformed_props(self):
        from apps.ai.services.learning_agent import _read_plan_tasks

        rows = [{"id": "t1", "name": "broken", "props": "{not-json"}]
        with patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q:
            q.return_value = rows
            tasks = await _read_plan_tasks("u1", "p1")

        assert len(tasks) == 1
        assert tasks[0]["props"] == {}


# ─── clear_existing_schedule ──────────────────────────────────────────────


class TestClearExistingSchedule:
    async def test_only_cancels_events_for_target_plan(self):
        from apps.ai.services.learning_agent import clear_existing_schedule

        # Two events: one for our plan, one for a different plan
        rows = [
            {"id": "e1", "payload": json.dumps({"related_target_id": "plan-1"})},
            {"id": "e2", "payload": json.dumps({"related_target_id": "plan-2"})},
            {"id": "e3", "payload": json.dumps({"related_target_id": "plan-1"})},
        ]
        with (
            patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(f"{LA_MODULE}.scheduler.cancel_event", new_callable=AsyncMock) as cancel,
        ):
            q.return_value = rows
            cancel.return_value = True
            n = await clear_existing_schedule("u1", "plan-1")

        # e1 and e3 belong to plan-1 → cancelled
        assert n == 2
        cancelled_ids = [c.args[0] for c in cancel.await_args_list]
        assert "e1" in cancelled_ids and "e3" in cancelled_ids
        assert "e2" not in cancelled_ids

    async def test_zero_when_no_matches(self):
        from apps.ai.services.learning_agent import clear_existing_schedule

        with (
            patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(f"{LA_MODULE}.scheduler.cancel_event", new_callable=AsyncMock),
        ):
            q.return_value = []
            n = await clear_existing_schedule("u1", "plan-1")

        assert n == 0


# ─── generate_learning_schedule ───────────────────────────────────────────


_FAKE_GOAL = {
    "id": "goal-1",
    "title": "Aprender cálculo en 8 semanas",
    "plan_id": "plan-1",
    "time_per_week": 4.0,
    "deadline": None,
    "status": "active",
}


class TestGenerateLearningSchedule:
    async def test_raises_when_goal_missing(self, mock_get_goal):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = None
        with pytest.raises(ValueError, match="not found"):
            await generate_learning_schedule("u1", "ghost")

    async def test_raises_when_goal_has_no_plan(self, mock_get_goal):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = {**_FAKE_GOAL, "plan_id": None}
        with pytest.raises(ValueError, match="no plan"):
            await generate_learning_schedule("u1", "goal-1")

    async def test_returns_empty_when_plan_has_no_tasks(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = []
        result = await generate_learning_schedule("u1", "goal-1")

        assert result["blocks_created"] == 0
        assert result["check_ins_created"] == 0
        assert result["events"] == []
        mock_schedule.assert_not_called()

    async def test_creates_one_block_per_task(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [
            _task("Repasar derivadas", task_type="learn"),
            _task("Hacer ejercicios", task_type="practice", task_index=1),
            _task("Repaso flashcards", task_type="review", task_index=2),
        ]
        result = await generate_learning_schedule(
            "u1", "goal-1", hours_per_week=4.0
        )

        # 3 tasks → 3 blocks; check-in cadence is every 5 tasks → 0 check-ins
        assert result["blocks_created"] == 3
        assert result["check_ins_created"] == 0
        # Order in `events` is reverse-chronological per the contract
        assert len(result["events"]) == 3

    async def test_inserts_check_in_every_5_tasks(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [
            _task(f"Task {i}", task_index=i) for i in range(11)
        ]
        result = await generate_learning_schedule(
            "u1", "goal-1", hours_per_week=4.0
        )

        # 11 tasks at every-5 cadence → 2 check-ins (after task 5 and 10)
        assert result["blocks_created"] == 11
        assert result["check_ins_created"] == 2

    async def test_picks_kind_per_task_type(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [
            _task("Lectura", task_type="learn"),
            _task("Práctica", task_type="practice", task_index=1),
            _task("Repaso", task_type="review", task_index=2),
        ]
        await generate_learning_schedule("u1", "goal-1", hours_per_week=4.0)

        kinds = [c.kwargs["kind"] for c in mock_schedule.await_args_list]
        assert kinds == ["study_session", "focus_block", "review_session"]

    async def test_blocks_anchored_at_energy_peak_hour(
        self, mock_get_goal, mock_read_tasks, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [_task("T1")]

        # Stub energy_hour to morning (07:00)
        with patch(f"{LA_MODULE}._read_user_energy_hour", new_callable=AsyncMock) as eh:
            eh.return_value = 7
            await generate_learning_schedule(
                "u1", "goal-1", hours_per_week=4.0,
                start_iso=datetime(2026, 5, 4, 12, 0, tzinfo=UTC).isoformat(),  # Monday noon
            )

        when = mock_schedule.await_args_list[0].kwargs["when_iso"]
        dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
        assert dt.hour == 7

    async def test_stops_at_deadline(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [_task(f"T{i}", task_index=i) for i in range(20)]

        # Deadline is 5 days from a Monday start → should fit ~2-3 sessions
        start = datetime(2026, 5, 4, 12, 0, tzinfo=UTC)  # Mon
        deadline = start + timedelta(days=5)
        result = await generate_learning_schedule(
            "u1", "goal-1",
            hours_per_week=4.0,
            start_iso=start.isoformat(),
            deadline_iso=deadline.isoformat(),
        )

        assert result["blocks_created"] < 20
        # Every block_at must be ≤ deadline
        for ev_call in mock_schedule.await_args_list:
            when = datetime.fromisoformat(ev_call.kwargs["when_iso"].replace("Z", "+00:00"))
            assert when <= deadline

    async def test_related_target_id_is_plan_id(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [_task("T1")]
        await generate_learning_schedule("u1", "goal-1", hours_per_week=4.0)

        assert mock_schedule.await_args_list[0].kwargs["related_target_id"] == "plan-1"

    async def test_created_by_is_learning_agent(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [_task("T1")]
        await generate_learning_schedule("u1", "goal-1", hours_per_week=4.0)

        assert mock_schedule.await_args_list[0].kwargs["created_by"] == "learning_agent"

    async def test_replace_existing_calls_clear(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [_task("T1")]

        with patch(f"{LA_MODULE}.clear_existing_schedule", new_callable=AsyncMock) as clear:
            clear.return_value = 7
            result = await generate_learning_schedule(
                "u1", "goal-1", hours_per_week=4.0, replace_existing=True
            )

        clear.assert_awaited_once_with("u1", "plan-1")
        assert result["cancelled_previous"] == 7

    async def test_replace_existing_false_skips_clear(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [_task("T1")]

        with patch(f"{LA_MODULE}.clear_existing_schedule", new_callable=AsyncMock) as clear:
            await generate_learning_schedule(
                "u1", "goal-1", hours_per_week=4.0, replace_existing=False
            )

        clear.assert_not_called()

    async def test_uses_goal_default_hours_when_not_provided(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = {**_FAKE_GOAL, "time_per_week": 8.0}
        mock_read_tasks.return_value = [_task("T1")]
        # No hours_per_week passed → should pull 8.0 from the goal
        result = await generate_learning_schedule("u1", "goal-1")
        # 8h/week → 4 sessions → weekdays {Mon, Tue, Wed, Fri}
        assert result["blocks_created"] == 1

    async def test_first_and_last_block_at_in_result(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [_task(f"T{i}", task_index=i) for i in range(3)]
        result = await generate_learning_schedule("u1", "goal-1", hours_per_week=4.0)

        assert result["first_block_at"] is not None
        assert result["last_block_at"] is not None
        # First ≤ last
        first_dt = datetime.fromisoformat(result["first_block_at"].replace("Z", "+00:00"))
        last_dt = datetime.fromisoformat(result["last_block_at"].replace("Z", "+00:00"))
        assert first_dt <= last_dt

    async def test_description_includes_goal_title(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [_task("T1", description="repasar capítulo 3")]
        await generate_learning_schedule("u1", "goal-1", hours_per_week=4.0)

        desc = mock_schedule.await_args_list[0].kwargs["description"]
        assert "Aprender cálculo en 8 semanas" in desc
        assert "repasar capítulo 3" in desc

    async def test_metadata_carries_task_and_plan_ids(
        self, mock_get_goal, mock_read_tasks, mock_energy, mock_schedule, mock_clear
    ):
        from apps.ai.services.learning_agent import generate_learning_schedule

        mock_get_goal.return_value = _FAKE_GOAL
        mock_read_tasks.return_value = [_task("T1", task_index=0)]
        await generate_learning_schedule("u1", "goal-1", hours_per_week=4.0)

        meta = mock_schedule.await_args_list[0].kwargs["metadata"]
        assert meta["task_id"] == "task-0-0"
        assert meta["plan_id"] == "plan-1"
        assert meta["goal_id"] == "goal-1"


# ─── prefetch_upcoming_content ────────────────────────────────────────────


class TestPrefetchUpcomingContent:
    async def test_returns_zero_when_no_due_blocks(self):
        from apps.ai.services.learning_agent import prefetch_upcoming_content

        with patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q:
            q.return_value = []
            result = await prefetch_upcoming_content()

        assert result["prefetched"] == 0
        assert result["skipped"] == 0
        assert result["errors"] == 0

    async def test_skips_check_in_blocks(self):
        from apps.ai.services.learning_agent import prefetch_upcoming_content

        rows = [
            {
                "id": "e1",
                "user_id": "u1",
                "payload": json.dumps({"kind": "check_in", "task_id": "t1"}),
            }
        ]
        with (
            patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(
                "apps.ai.services.study_content.generate_content_for_task",
                new_callable=AsyncMock,
            ) as gen,
        ):
            q.return_value = rows
            result = await prefetch_upcoming_content()

        gen.assert_not_called()
        assert result["skipped"] == 1
        assert result["prefetched"] == 0

    async def test_skips_blocks_without_task_id(self):
        from apps.ai.services.learning_agent import prefetch_upcoming_content

        rows = [
            {"id": "e1", "user_id": "u1", "payload": json.dumps({"kind": "study_session"})}
        ]
        with (
            patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(
                "apps.ai.services.study_content.generate_content_for_task",
                new_callable=AsyncMock,
            ) as gen,
        ):
            q.return_value = rows
            result = await prefetch_upcoming_content()

        gen.assert_not_called()
        assert result["skipped"] == 1

    async def test_calls_generate_for_study_block_with_task_id(self):
        from apps.ai.services.learning_agent import prefetch_upcoming_content

        rows = [
            {
                "id": "e1", "user_id": "u-alice",
                "payload": json.dumps({"kind": "study_session", "task_id": "t-123"}),
            }
        ]
        with (
            patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(
                "apps.ai.services.study_content.generate_content_for_task",
                new_callable=AsyncMock,
            ) as gen,
        ):
            q.return_value = rows
            gen.return_value = {"task_id": "t-123", "content_type": "lesson", "generated": True}
            result = await prefetch_upcoming_content()

        gen.assert_awaited_once()
        kwargs = gen.await_args.kwargs
        assert kwargs["task_id"] == "t-123"
        assert kwargs["user_id"] == "u-alice"
        assert kwargs["force_regenerate"] is False
        assert result["prefetched"] == 1

    async def test_counts_cached_as_skipped(self):
        from apps.ai.services.learning_agent import prefetch_upcoming_content

        rows = [
            {
                "id": "e1", "user_id": "u1",
                "payload": json.dumps({"kind": "study_session", "task_id": "t1"}),
            }
        ]
        with (
            patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(
                "apps.ai.services.study_content.generate_content_for_task",
                new_callable=AsyncMock,
            ) as gen,
        ):
            q.return_value = rows
            gen.return_value = {"task_id": "t1", "content_type": "quiz", "cached": True}
            result = await prefetch_upcoming_content()

        assert result["skipped"] == 1
        assert result["prefetched"] == 0

    async def test_counts_errors(self):
        from apps.ai.services.learning_agent import prefetch_upcoming_content

        rows = [
            {
                "id": "e1", "user_id": "u1",
                "payload": json.dumps({"kind": "study_session", "task_id": "t1"}),
            }
        ]
        with (
            patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(
                "apps.ai.services.study_content.generate_content_for_task",
                new_callable=AsyncMock,
            ) as gen,
        ):
            q.return_value = rows
            gen.return_value = {"task_id": "t1", "error": "Task not found", "generated": False}
            result = await prefetch_upcoming_content()

        assert result["errors"] == 1

    async def test_processes_focus_block_and_review_session(self):
        from apps.ai.services.learning_agent import prefetch_upcoming_content

        rows = [
            {"id": "e1", "user_id": "u1",
             "payload": json.dumps({"kind": "focus_block", "task_id": "t-fb"})},
            {"id": "e2", "user_id": "u1",
             "payload": json.dumps({"kind": "review_session", "task_id": "t-rev"})},
            {"id": "e3", "user_id": "u1",
             "payload": json.dumps({"kind": "reminder", "task_id": "t-rem"})},
        ]
        with (
            patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(
                "apps.ai.services.study_content.generate_content_for_task",
                new_callable=AsyncMock,
            ) as gen,
        ):
            q.return_value = rows
            gen.return_value = {"task_id": "x", "content_type": "lesson", "generated": True}
            result = await prefetch_upcoming_content()

        # focus_block + review_session prefetched, reminder skipped
        assert gen.await_count == 2
        assert result["prefetched"] == 2
        assert result["skipped"] == 1

    async def test_lookahead_horizon_passed_to_query(self):
        from apps.ai.services.learning_agent import prefetch_upcoming_content

        with patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q:
            q.return_value = []
            await prefetch_upcoming_content(lookahead_minutes=10)

        params = q.call_args.args[1]
        horizon = datetime.fromisoformat(params["horizon"])
        delta = horizon - datetime.now(UTC)
        # Allow drift; should be ~10 min from now
        assert timedelta(minutes=8) < delta < timedelta(minutes=12)

    async def test_handles_malformed_payload(self):
        from apps.ai.services.learning_agent import prefetch_upcoming_content

        rows = [
            {"id": "e1", "user_id": "u1", "payload": "{not-json"},
        ]
        with (
            patch(f"{LA_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(
                "apps.ai.services.study_content.generate_content_for_task",
                new_callable=AsyncMock,
            ) as gen,
        ):
            q.return_value = rows
            result = await prefetch_upcoming_content()

        # Empty payload → no kind, no task_id → skipped
        gen.assert_not_called()
        assert result["skipped"] == 1
