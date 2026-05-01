"""Tests for apps.ai.services.srs — SM-2 algorithm and service functions."""

from unittest.mock import AsyncMock, patch
from datetime import UTC, datetime, timedelta

import pytest

SRS_MODULE = "apps.ai.services.srs"


# ─── SM-2 Algorithm ───────────────────────────────────────────────────────────

class TestSm2:
    def test_new_card_good_gives_interval_1(self):
        from apps.ai.services.srs import sm2
        _, reps, interval = sm2(2.5, 0, 0, quality=3)
        assert reps == 1
        assert interval == 1

    def test_first_rep_good_gives_interval_6(self):
        from apps.ai.services.srs import sm2
        _, reps, interval = sm2(2.5, 1, 1, quality=3)
        assert reps == 2
        assert interval == 6

    def test_subsequent_rep_multiplies_by_ease_factor(self):
        from apps.ai.services.srs import sm2
        _, reps, interval = sm2(2.5, 2, 6, quality=3)
        assert reps == 3
        assert interval == round(6 * 2.5)

    def test_again_resets_reps_and_shortens_interval(self):
        from apps.ai.services.srs import sm2
        _, reps, interval = sm2(2.5, 5, 20, quality=1)
        assert reps == 0
        assert interval == 1

    def test_again_decreases_ease_factor(self):
        from apps.ai.services.srs import sm2
        ef, _, _ = sm2(2.5, 3, 10, quality=1)
        assert ef < 2.5

    def test_ease_factor_never_drops_below_1_3(self):
        from apps.ai.services.srs import sm2
        ef, _, _ = sm2(1.3, 0, 0, quality=1)
        assert ef >= 1.3

    def test_easy_increases_ease_factor(self):
        from apps.ai.services.srs import sm2
        ef, _, _ = sm2(2.5, 2, 6, quality=4)
        assert ef > 2.5

    def test_hard_quality_continues_but_lowers_ease(self):
        # quality=2 (Hard) maps to SM-2 q=3 (>= 3) → reps increment, but EF barely changes
        from apps.ai.services.srs import sm2
        ef, reps, interval = sm2(2.5, 5, 20, quality=2)
        assert reps == 6                    # continues (not reset)
        assert interval == round(20 * 2.5)  # multiplied by current EF
        assert ef <= 2.5                    # EF does not grow with Hard


# ─── create_flashcard ─────────────────────────────────────────────────────────

class TestCreateFlashcard:
    async def test_returns_card_dict_with_expected_fields(self):
        from apps.ai.services.srs import create_flashcard

        fake_card = {
            "id": "card-1", "deck_id": "deck-1",
            "front": "Q", "back": "A",
            "ease_factor": 2.5, "reps": 0, "interval": 0,
            "due_date": "2024-01-01T00:00:00", "created_at": "2024-01-01T00:00:00",
            "last_reviewed_at": None,
        }

        with patch(f"{SRS_MODULE}.run_write", new_callable=AsyncMock) as mock_write:
            mock_write.return_value = [{"f": fake_card}]
            result = await create_flashcard("deck-1", "Q", "A")

        assert result["front"] == "Q"
        assert result["back"] == "A"
        assert result["reps"] == 0
        assert result["ease_factor"] == 2.5

    async def test_uses_run_write_not_run_query(self):
        from apps.ai.services.srs import create_flashcard

        fake_card = {
            "id": "c", "deck_id": "d", "front": "f", "back": "b",
            "ease_factor": 2.5, "reps": 0, "interval": 0,
            "due_date": "t", "created_at": "t", "last_reviewed_at": None,
        }

        with (
            patch(f"{SRS_MODULE}.run_write", new_callable=AsyncMock) as mock_write,
            patch(f"{SRS_MODULE}.run_query", new_callable=AsyncMock) as mock_query,
        ):
            mock_write.return_value = [{"f": fake_card}]
            await create_flashcard("deck-1", "Q", "A")

        mock_write.assert_awaited_once()
        mock_query.assert_not_awaited()

    async def test_raises_when_deck_not_found(self):
        from apps.ai.services.srs import create_flashcard

        with patch(f"{SRS_MODULE}.run_write", new_callable=AsyncMock) as mock_write:
            mock_write.return_value = []  # empty = deck not found
            with pytest.raises(ValueError, match="not found"):
                await create_flashcard("bad-deck", "Q", "A")


# ─── update_note_metadata ─────────────────────────────────────────────────────

class TestUpdateNoteMetadata:
    async def test_returns_updated_card(self):
        from apps.ai.services.srs import update_note_metadata

        fake_card = {
            "id": "c1", "deck_id": "d1", "front": "Q", "back": "A",
            "ease_factor": 2.5, "reps": 0, "interval": 0,
            "due_date": "t", "created_at": "t", "last_reviewed_at": None,
            "color": "red", "pinned": True, "archived": False,
            "is_checklist": False, "labels": "[]",
        }

        with patch(f"{SRS_MODULE}.run_write", new_callable=AsyncMock) as mock_write:
            mock_write.return_value = [{"f": fake_card}]
            result = await update_note_metadata("c1", color="red", pinned=True)

        assert result["color"] == "red"
        assert result["pinned"] is True

    async def test_uses_run_write_not_run_query(self):
        from apps.ai.services.srs import update_note_metadata

        fake_card = {
            "id": "c1", "deck_id": "d1", "front": "Q", "back": "A",
            "ease_factor": 2.5, "reps": 0, "interval": 0,
            "due_date": "t", "created_at": "t", "last_reviewed_at": None,
        }

        with (
            patch(f"{SRS_MODULE}.run_write", new_callable=AsyncMock) as mock_write,
            patch(f"{SRS_MODULE}.run_query", new_callable=AsyncMock) as mock_query,
        ):
            mock_write.return_value = [{"f": fake_card}]
            await update_note_metadata("c1", color="blue")

        mock_write.assert_awaited_once()
        mock_query.assert_not_awaited()

    async def test_returns_empty_dict_when_card_not_found(self):
        from apps.ai.services.srs import update_note_metadata

        with patch(f"{SRS_MODULE}.run_write", new_callable=AsyncMock) as mock_write:
            mock_write.return_value = []
            result = await update_note_metadata("bad-id", color="red")

        assert result == {}

    async def test_only_sets_provided_fields(self):
        from apps.ai.services.srs import update_note_metadata

        fake_card = {
            "id": "c1", "deck_id": "d1", "front": "Q", "back": "A",
            "ease_factor": 2.5, "reps": 0, "interval": 0,
            "due_date": "t", "created_at": "t", "last_reviewed_at": None,
        }

        with patch(f"{SRS_MODULE}.run_write", new_callable=AsyncMock) as mock_write:
            mock_write.return_value = [{"f": fake_card}]
            await update_note_metadata("c1", pinned=True)

        cypher: str = mock_write.call_args[0][0]
        assert "pinned" in cypher
        assert "color" not in cypher


# ─── review_card ──────────────────────────────────────────────────────────────

class TestReviewCard:
    async def test_applies_sm2_and_persists(self):
        from apps.ai.services.srs import review_card

        fake_card = {
            "id": "c1", "deck_id": "d1", "front": "Q", "back": "A",
            "ease_factor": 2.5, "reps": 0, "interval": 0,
            "due_date": "2024-01-01T00:00:00", "created_at": "2024-01-01T00:00:00",
            "last_reviewed_at": None,
        }

        with (
            patch(f"{SRS_MODULE}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{SRS_MODULE}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.return_value = [{"f": fake_card}]
            mock_write.return_value = []
            result = await review_card("c1", quality=3)  # Good

        mock_write.assert_awaited_once()
        assert result["reps"] == 1
        assert result["interval"] == 1

    async def test_raises_when_card_not_found(self):
        from apps.ai.services.srs import review_card

        with patch(f"{SRS_MODULE}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = []
            with pytest.raises(ValueError, match="not found"):
                await review_card("bad-id", quality=3)

    async def test_due_date_advances_by_interval(self):
        from apps.ai.services.srs import review_card

        fake_card = {
            "id": "c1", "deck_id": "d1", "front": "Q", "back": "A",
            "ease_factor": 2.5, "reps": 1, "interval": 1,
            "due_date": "2024-01-01T00:00:00", "created_at": "2024-01-01T00:00:00",
            "last_reviewed_at": None,
        }

        with (
            patch(f"{SRS_MODULE}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{SRS_MODULE}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.return_value = [{"f": fake_card}]
            mock_write.return_value = []
            result = await review_card("c1", quality=3)  # reps=1 → interval becomes 6

        # interval should now be 6 days
        assert result["interval"] == 6
        due = datetime.fromisoformat(result["due_date"])
        now = datetime.now(UTC)
        delta = (due - now).days
        # Should be approximately 5-6 days ahead
        assert 5 <= delta <= 6
