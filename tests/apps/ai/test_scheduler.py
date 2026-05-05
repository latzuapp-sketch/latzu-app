"""Tests for apps.ai.services.scheduler — scheduled events backing the calendar.

Each public function is exercised against mocked Neo4j drivers. We don't hit
the database; instead we capture the cypher payloads and assert behavior.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

SCHEDULER_MODULE = "apps.ai.services.scheduler"


def _iso_in(minutes: int) -> str:
    return (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()


# Local fixtures — scheduler.py does `from core.db import run_query, run_write`,
# so the module-level reference is what we patch here.

@pytest.fixture
def mock_scheduler_query():
    with patch(f"{SCHEDULER_MODULE}.run_query", new_callable=AsyncMock) as m:
        m.return_value = []
        yield m


@pytest.fixture
def mock_scheduler_write():
    with patch(f"{SCHEDULER_MODULE}.run_write", new_callable=AsyncMock) as m:
        m.return_value = []
        yield m


# ─── Helpers ───────────────────────────────────────────────────────────────


class TestNormalizeChannels:
    def test_none_returns_default(self):
        from apps.ai.services.scheduler import _normalize_channels, DEFAULT_CHANNELS

        assert _normalize_channels(None) == list(DEFAULT_CHANNELS)

    def test_keeps_known_channels(self):
        from apps.ai.services.scheduler import _normalize_channels

        assert _normalize_channels(["whatsapp", "email"]) == ["whatsapp", "email"]

    def test_drops_unknown_channels(self):
        from apps.ai.services.scheduler import _normalize_channels

        # 'push' was removed from VALID_CHANNELS — must be silently dropped
        assert _normalize_channels(["push", "whatsapp"]) == ["whatsapp"]

    def test_dedupes_repeats(self):
        from apps.ai.services.scheduler import _normalize_channels

        assert _normalize_channels(["email", "email", "whatsapp"]) == ["email", "whatsapp"]

    def test_lowercases_and_strips(self):
        from apps.ai.services.scheduler import _normalize_channels

        assert _normalize_channels(["  Email  ", "WHATSAPP"]) == ["email", "whatsapp"]


class TestParseIso:
    def test_parses_aware_iso(self):
        from apps.ai.services.scheduler import _parse_iso

        dt = _parse_iso("2026-05-04T15:00:00+00:00")
        assert dt.tzinfo is not None
        assert dt.year == 2026

    def test_parses_z_suffix(self):
        from apps.ai.services.scheduler import _parse_iso

        dt = _parse_iso("2026-05-04T15:00:00Z")
        assert dt.tzinfo is not None

    def test_naive_isoformat_assumed_utc(self):
        from apps.ai.services.scheduler import _parse_iso

        dt = _parse_iso("2026-05-04T15:00:00")
        assert dt.tzinfo == UTC

    def test_invalid_raises_valueerror(self):
        from apps.ai.services.scheduler import _parse_iso

        with pytest.raises(ValueError):
            _parse_iso("not-a-date")


class TestRowToEvent:
    def test_extracts_payload_fields(self):
        from apps.ai.services.scheduler import _row_to_event

        row = {
            "a": {
                "id": "e1",
                "user_id": "u1",
                "title": "Estudiar derivadas",
                "description": "Cap 3",
                "deliver_at": "2026-05-04T15:00:00+00:00",
                "status": "pending",
                "created_at": "2026-05-04T10:00:00+00:00",
                "updated_at": "2026-05-04T10:00:00+00:00",
                "delivered_at": None,
                "payload": json.dumps(
                    {
                        "kind": "study_session",
                        "duration_minutes": 30,
                        "reminder_minutes_before": 5,
                        "related_target_id": "task-9",
                        "created_by": "agent",
                        "snoozed_count": 1,
                        "channels": ["email"],
                        "delivered_via": {"email": "2026-05-04T15:00:00+00:00"},
                    }
                ),
            }
        }
        ev = _row_to_event(row)
        assert ev["id"] == "e1"
        assert ev["kind"] == "study_session"
        assert ev["duration_minutes"] == 30
        assert ev["snoozed_count"] == 1
        assert ev["channels"] == ["email"]
        assert ev["delivered_via"] == {"email": "2026-05-04T15:00:00+00:00"}

    def test_missing_payload_uses_defaults(self):
        from apps.ai.services.scheduler import _row_to_event

        row = {
            "a": {
                "id": "e2",
                "user_id": "u1",
                "title": "x",
                "description": "",
                "deliver_at": "2026-05-04T15:00:00+00:00",
                "status": "pending",
                "created_at": None,
                "updated_at": None,
                "delivered_at": None,
                "payload": None,
            }
        }
        ev = _row_to_event(row)
        assert ev["kind"] == "reminder"
        assert ev["snoozed_count"] == 0
        assert ev["created_by"] == "agent"

    def test_malformed_payload_treated_as_empty(self):
        from apps.ai.services.scheduler import _row_to_event

        row = {
            "a": {
                "id": "e3",
                "user_id": "u1",
                "title": "x",
                "description": "",
                "deliver_at": "2026-05-04T15:00:00+00:00",
                "status": "pending",
                "created_at": None,
                "updated_at": None,
                "delivered_at": None,
                "payload": "{not-json",
            }
        }
        ev = _row_to_event(row)
        assert ev["kind"] == "reminder"
        assert ev["snoozed_count"] == 0


# ─── schedule_event ────────────────────────────────────────────────────────


class TestScheduleEvent:
    async def test_creates_event_and_returns_full_row(self, mock_scheduler_write):
        from apps.ai.services.scheduler import schedule_event

        ev = await schedule_event(
            user_id="u1",
            kind="study_session",
            title="Repasar L'Hôpital",
            when_iso=_iso_in(60),
            description="cap 4",
            duration_minutes=45,
        )
        assert ev["user_id"] == "u1"
        assert ev["kind"] == "study_session"
        assert ev["title"] == "Repasar L'Hôpital"
        assert ev["status"] == "pending"
        assert ev["duration_minutes"] == 45
        assert mock_scheduler_write.await_count == 1

    async def test_rejects_unknown_kind(self):
        from apps.ai.services.scheduler import schedule_event

        with pytest.raises(ValueError, match="Unknown event kind"):
            await schedule_event(
                user_id="u1",
                kind="not-a-kind",
                title="x",
                when_iso=_iso_in(60),
            )

    async def test_rejects_past_event(self):
        from apps.ai.services.scheduler import schedule_event

        past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        with pytest.raises(ValueError, match="past"):
            await schedule_event(
                user_id="u1",
                kind="reminder",
                title="x",
                when_iso=past,
            )

    async def test_default_duration_applied_when_omitted(self, mock_scheduler_write):
        from apps.ai.services.scheduler import schedule_event, DEFAULT_DURATION_MIN

        ev = await schedule_event(
            user_id="u1", kind="reminder", title="x", when_iso=_iso_in(30)
        )
        assert ev["duration_minutes"] == DEFAULT_DURATION_MIN

    async def test_duration_clamped_to_max(self, mock_scheduler_write):
        from apps.ai.services.scheduler import schedule_event, MAX_DURATION_MIN

        ev = await schedule_event(
            user_id="u1",
            kind="focus_block",
            title="long",
            when_iso=_iso_in(30),
            duration_minutes=99999,
        )
        assert ev["duration_minutes"] == MAX_DURATION_MIN

    async def test_duration_clamped_to_min_one(self, mock_scheduler_write):
        from apps.ai.services.scheduler import schedule_event

        ev = await schedule_event(
            user_id="u1",
            kind="focus_block",
            title="tiny",
            when_iso=_iso_in(30),
            duration_minutes=-3,
        )
        assert ev["duration_minutes"] == 1

    async def test_title_truncated_to_200(self, mock_scheduler_write):
        from apps.ai.services.scheduler import schedule_event

        long_title = "x" * 500
        ev = await schedule_event(
            user_id="u1", kind="reminder", title=long_title, when_iso=_iso_in(30)
        )
        assert len(ev["title"]) == 200

    async def test_description_truncated_to_1000(self, mock_scheduler_write):
        from apps.ai.services.scheduler import schedule_event

        long_desc = "x" * 5000
        ev = await schedule_event(
            user_id="u1",
            kind="reminder",
            title="t",
            when_iso=_iso_in(30),
            description=long_desc,
        )
        assert len(ev["description"]) == 1000

    async def test_writes_agent_action_with_scheduled_event_type(self, mock_scheduler_write):
        from apps.ai.services.scheduler import schedule_event

        await schedule_event(
            user_id="u1", kind="reminder", title="t", when_iso=_iso_in(30)
        )
        # First positional arg is the cypher string
        cypher = mock_scheduler_write.call_args.args[0]
        assert "CREATE (a:AgentAction" in cypher
        assert "type: 'scheduled_event'" in cypher

    async def test_invalid_channels_silently_dropped(self, mock_scheduler_write):
        from apps.ai.services.scheduler import schedule_event

        ev = await schedule_event(
            user_id="u1",
            kind="reminder",
            title="t",
            when_iso=_iso_in(30),
            channels=["push", "whatsapp", "discord"],
        )
        assert ev["channels"] == ["whatsapp"]


# ─── list_upcoming ─────────────────────────────────────────────────────────


class TestListUpcoming:
    async def test_returns_normalised_event_dicts(self, mock_scheduler_query):
        from apps.ai.services.scheduler import list_upcoming

        mock_scheduler_query.return_value = [
            {
                "a": {
                    "id": "e1",
                    "user_id": "u1",
                    "title": "Estudio",
                    "description": "",
                    "deliver_at": "2026-05-04T15:00:00+00:00",
                    "status": "pending",
                    "created_at": "2026-05-04T10:00:00+00:00",
                    "updated_at": "2026-05-04T10:00:00+00:00",
                    "delivered_at": None,
                    "payload": json.dumps(
                        {"kind": "study_session", "duration_minutes": 25}
                    ),
                }
            }
        ]
        events = await list_upcoming("u1", days_ahead=7)
        assert len(events) == 1
        assert events[0]["kind"] == "study_session"
        assert events[0]["scheduled_at"] == "2026-05-04T15:00:00+00:00"

    async def test_passes_days_ahead_into_horizon(self, mock_scheduler_query):
        from apps.ai.services.scheduler import list_upcoming

        mock_scheduler_query.return_value = []
        await list_upcoming("u1", days_ahead=30)
        params = mock_scheduler_query.call_args.args[1]
        horizon_dt = datetime.fromisoformat(params["horizon"])
        delta = horizon_dt - datetime.now(UTC)
        assert timedelta(days=29) < delta < timedelta(days=31)

    async def test_include_past_unfired_uses_epoch_floor(self, mock_scheduler_query):
        from apps.ai.services.scheduler import list_upcoming

        mock_scheduler_query.return_value = []
        await list_upcoming("u1", include_past_unfired=True)
        params = mock_scheduler_query.call_args.args[1]
        assert params["floor"].startswith("1970-")

    async def test_exclude_past_unfired_uses_now_floor(self, mock_scheduler_query):
        from apps.ai.services.scheduler import list_upcoming

        mock_scheduler_query.return_value = []
        await list_upcoming("u1", include_past_unfired=False)
        params = mock_scheduler_query.call_args.args[1]
        assert not params["floor"].startswith("1970-")

    async def test_results_ordered_asc_in_cypher(self, mock_scheduler_query):
        from apps.ai.services.scheduler import list_upcoming

        mock_scheduler_query.return_value = []
        await list_upcoming("u1")
        cypher = mock_scheduler_query.call_args.args[0]
        assert "ORDER BY a.deliver_at ASC" in cypher


# ─── get_event ─────────────────────────────────────────────────────────────


class TestGetEvent:
    async def test_returns_event_when_found(self, mock_scheduler_query):
        from apps.ai.services.scheduler import get_event

        mock_scheduler_query.return_value = [
            {
                "a": {
                    "id": "e1",
                    "user_id": "u1",
                    "title": "x",
                    "description": "",
                    "deliver_at": "2026-05-04T15:00:00+00:00",
                    "status": "pending",
                    "created_at": None,
                    "updated_at": None,
                    "delivered_at": None,
                    "payload": json.dumps({"kind": "reminder"}),
                }
            }
        ]
        ev = await get_event("e1", "u1")
        assert ev is not None
        assert ev["id"] == "e1"

    async def test_returns_none_when_not_found(self, mock_scheduler_query):
        from apps.ai.services.scheduler import get_event

        mock_scheduler_query.return_value = []
        assert await get_event("ghost", "u1") is None

    async def test_filters_by_user_id_in_cypher(self, mock_scheduler_query):
        from apps.ai.services.scheduler import get_event

        mock_scheduler_query.return_value = []
        await get_event("e1", "u-mine")
        params = mock_scheduler_query.call_args.args[1]
        assert params["uid"] == "u-mine"


# ─── cancel_event ──────────────────────────────────────────────────────────


class TestCancelEvent:
    async def test_returns_true_when_match_found(self, mock_scheduler_query):
        from apps.ai.services.scheduler import cancel_event

        mock_scheduler_query.return_value = [{"id": "e1"}]
        ok = await cancel_event("e1", "u1")
        assert ok is True

    async def test_returns_false_when_no_match(self, mock_scheduler_query):
        from apps.ai.services.scheduler import cancel_event

        mock_scheduler_query.return_value = []
        ok = await cancel_event("ghost", "u1")
        assert ok is False

    async def test_sets_status_cancelled(self, mock_scheduler_query):
        from apps.ai.services.scheduler import cancel_event

        mock_scheduler_query.return_value = [{"id": "e1"}]
        await cancel_event("e1", "u1")
        cypher = mock_scheduler_query.call_args.args[0]
        assert "SET a.status = 'cancelled'" in cypher


# ─── snooze_event ──────────────────────────────────────────────────────────


class TestSnoozeEvent:
    async def test_returns_none_when_event_missing(self):
        from apps.ai.services.scheduler import snooze_event

        with patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as m:
            m.return_value = None
            assert await snooze_event("ghost", "u1") is None

    async def test_pushes_deliver_at_forward(self):
        from apps.ai.services.scheduler import snooze_event

        original_dt = datetime.now(UTC) + timedelta(minutes=10)
        existing = {
            "id": "e1",
            "user_id": "u1",
            "scheduled_at": original_dt.isoformat(),
            "status": "pending",
        }
        with (
            patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as g,
            patch(f"{SCHEDULER_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(f"{SCHEDULER_MODULE}.run_write", new_callable=AsyncMock) as w,
        ):
            g.return_value = existing
            q.return_value = [{"payload": json.dumps({"snoozed_count": 0})}]
            await snooze_event("e1", "u1", minutes=20)

            params = w.call_args.args[1]
            new_dt = datetime.fromisoformat(params["new_deliver"])
            # Approx: original + 20 min, with some jitter
            expected = original_dt + timedelta(minutes=20)
            assert abs((new_dt - expected).total_seconds()) < 5

    async def test_increments_snooze_count_in_payload(self):
        from apps.ai.services.scheduler import snooze_event

        existing = {
            "id": "e1",
            "user_id": "u1",
            "scheduled_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            "status": "pending",
        }
        with (
            patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as g,
            patch(f"{SCHEDULER_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(f"{SCHEDULER_MODULE}.run_write", new_callable=AsyncMock) as w,
        ):
            g.return_value = existing
            q.return_value = [{"payload": json.dumps({"snoozed_count": 2})}]
            await snooze_event("e1", "u1", minutes=15)

            params = w.call_args.args[1]
            payload = json.loads(params["payload"])
            assert payload["snoozed_count"] == 3

    async def test_clamps_minutes_to_24h(self):
        from apps.ai.services.scheduler import snooze_event

        existing = {
            "id": "e1",
            "user_id": "u1",
            "scheduled_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            "status": "pending",
        }
        with (
            patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as g,
            patch(f"{SCHEDULER_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(f"{SCHEDULER_MODULE}.run_write", new_callable=AsyncMock) as w,
        ):
            g.return_value = existing
            q.return_value = [{"payload": "{}"}]
            await snooze_event("e1", "u1", minutes=999_999)

            params = w.call_args.args[1]
            payload = json.loads(params["payload"])
            assert payload["last_snooze_minutes"] == 60 * 24

    async def test_re_arms_status_to_pending(self):
        from apps.ai.services.scheduler import snooze_event

        existing = {
            "id": "e1",
            "user_id": "u1",
            "scheduled_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            "status": "delivered",
        }
        with (
            patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as g,
            patch(f"{SCHEDULER_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(f"{SCHEDULER_MODULE}.run_write", new_callable=AsyncMock) as w,
        ):
            g.return_value = existing
            q.return_value = [{"payload": "{}"}]
            await snooze_event("e1", "u1", minutes=10)

            cypher = w.call_args.args[0]
            assert "a.status = 'pending'" in cypher


# ─── reschedule_event ──────────────────────────────────────────────────────


class TestRescheduleEvent:
    async def test_returns_none_when_event_missing(self):
        from apps.ai.services.scheduler import reschedule_event

        with patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as g:
            g.return_value = None
            result = await reschedule_event("ghost", "u1", _iso_in(60))
        assert result is None

    async def test_rejects_past_time(self):
        from apps.ai.services.scheduler import reschedule_event

        past = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
        with pytest.raises(ValueError, match="past"):
            await reschedule_event("e1", "u1", past)

    async def test_writes_new_deliver_at_and_rearms_pending(self):
        from apps.ai.services.scheduler import reschedule_event

        new_when = _iso_in(120)
        with (
            patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as g,
            patch(f"{SCHEDULER_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(f"{SCHEDULER_MODULE}.run_write", new_callable=AsyncMock) as w,
        ):
            g.return_value = {"id": "e1", "user_id": "u1", "scheduled_at": _iso_in(10)}
            q.return_value = [{"payload": json.dumps({"snoozed_count": 0})}]
            await reschedule_event("e1", "u1", new_when)

            params = w.call_args.args[1]
            assert params["new_deliver"].startswith(new_when[:10])  # same date prefix
            cypher = w.call_args.args[0]
            assert "a.status = 'pending'" in cypher
            assert "a.delivered_at = null" in cypher

    async def test_does_not_increment_snooze_counter(self):
        from apps.ai.services.scheduler import reschedule_event

        with (
            patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as g,
            patch(f"{SCHEDULER_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(f"{SCHEDULER_MODULE}.run_write", new_callable=AsyncMock) as w,
        ):
            g.return_value = {"id": "e1", "user_id": "u1", "scheduled_at": _iso_in(10)}
            q.return_value = [{"payload": json.dumps({"snoozed_count": 5})}]
            await reschedule_event("e1", "u1", _iso_in(120))

            params = w.call_args.args[1]
            payload = json.loads(params["payload"])
            assert payload["snoozed_count"] == 5  # unchanged

    async def test_updates_duration_when_provided(self):
        from apps.ai.services.scheduler import reschedule_event

        with (
            patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as g,
            patch(f"{SCHEDULER_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(f"{SCHEDULER_MODULE}.run_write", new_callable=AsyncMock) as w,
        ):
            g.return_value = {"id": "e1", "user_id": "u1", "scheduled_at": _iso_in(10)}
            q.return_value = [{"payload": json.dumps({"duration_minutes": 25})}]
            await reschedule_event("e1", "u1", _iso_in(60), new_duration_minutes=90)

            params = w.call_args.args[1]
            payload = json.loads(params["payload"])
            assert payload["duration_minutes"] == 90

    async def test_duration_clamped_to_max(self):
        from apps.ai.services.scheduler import reschedule_event, MAX_DURATION_MIN

        with (
            patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as g,
            patch(f"{SCHEDULER_MODULE}.run_query", new_callable=AsyncMock) as q,
            patch(f"{SCHEDULER_MODULE}.run_write", new_callable=AsyncMock) as w,
        ):
            g.return_value = {"id": "e1", "user_id": "u1", "scheduled_at": _iso_in(10)}
            q.return_value = [{"payload": "{}"}]
            await reschedule_event("e1", "u1", _iso_in(60), new_duration_minutes=99_999)

            params = w.call_args.args[1]
            payload = json.loads(params["payload"])
            assert payload["duration_minutes"] == MAX_DURATION_MIN


# ─── respond_to_event ──────────────────────────────────────────────────────


class TestRespondToEvent:
    async def test_skip_calls_cancel(self):
        from apps.ai.services.scheduler import respond_to_event

        with (
            patch(f"{SCHEDULER_MODULE}.cancel_event", new_callable=AsyncMock) as cancel,
            patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as get,
        ):
            cancel.return_value = True
            get.return_value = {"id": "e1", "status": "cancelled"}
            await respond_to_event("e1", "u1", "skip")
            cancel.assert_awaited_once()

    async def test_snooze_15_calls_snooze_with_15(self):
        from apps.ai.services.scheduler import respond_to_event

        with patch(f"{SCHEDULER_MODULE}.snooze_event", new_callable=AsyncMock) as sn:
            sn.return_value = {"id": "e1"}
            await respond_to_event("e1", "u1", "snooze_15")
            sn.assert_awaited_once_with("e1", "u1", minutes=15)

    async def test_start_marks_responded(self):
        from apps.ai.services.scheduler import respond_to_event

        with (
            patch(f"{SCHEDULER_MODULE}.run_write", new_callable=AsyncMock) as w,
            patch(f"{SCHEDULER_MODULE}.get_event", new_callable=AsyncMock) as g,
        ):
            g.return_value = {"id": "e1", "status": "responded"}
            await respond_to_event("e1", "u1", "start")
            cypher = w.call_args.args[0]
            assert "a.status = 'responded'" in cypher
            assert "a.user_response = 'start'" in cypher

    async def test_unknown_response_raises(self):
        from apps.ai.services.scheduler import respond_to_event

        with pytest.raises(ValueError, match="Unknown response value"):
            await respond_to_event("e1", "u1", "bogus")
