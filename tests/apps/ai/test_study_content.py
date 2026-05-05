"""Tests for apps.ai.services.study_content — focus on the structured-block
lesson generator added for Phase 5a (interactive lessons)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from apps.ai.services.study_content import (
    _LESSON_BLOCK_TYPES,
    _LESSON_MAX_BLOCKS,
    _fallback_lesson_block,
    _generate_lesson_blocks,
    _validate_lesson_blocks,
    generate_content_for_task,
)

SC_MODULE = "apps.ai.services.study_content"


# ─── _validate_lesson_blocks ──────────────────────────────────────────────────


def test_validate_drops_unknown_types():
    blocks = [
        {"type": "content", "markdown": "hello"},
        {"type": "bogus", "value": 1},
        {"type": "callout", "variant": "info", "body": "tip"},
    ]
    out = _validate_lesson_blocks(blocks)
    assert [b["type"] for b in out] == ["content", "callout"]


def test_validate_drops_missing_required_fields():
    blocks = [
        {"type": "content"},  # missing markdown
        {"type": "callout", "variant": "info"},  # missing body
        {"type": "exercise"},  # missing prompt
        {"type": "content", "markdown": "ok"},
    ]
    out = _validate_lesson_blocks(blocks)
    assert len(out) == 1 and out[0]["markdown"] == "ok"


def test_validate_quiz_integrity():
    blocks = [
        {"type": "quiz", "question": "q?", "options": ["a"], "correctIndex": 0},  # too few options
        {"type": "quiz", "question": "q?", "options": ["a", "b"], "correctIndex": 5},  # OOB
        {"type": "quiz", "question": "q?", "options": ["a", "b", "c"], "correctIndex": "1"},  # wrong type
        {"type": "quiz", "question": "q?", "options": ["a", "b"], "correctIndex": 1},  # valid
    ]
    out = _validate_lesson_blocks(blocks)
    assert len(out) == 1 and out[0]["correctIndex"] == 1


def test_validate_caps_at_max():
    blocks = [{"type": "content", "markdown": f"para {i}"} for i in range(_LESSON_MAX_BLOCKS + 5)]
    out = _validate_lesson_blocks(blocks)
    assert len(out) == _LESSON_MAX_BLOCKS


def test_validate_non_list_returns_empty():
    assert _validate_lesson_blocks(None) == []
    assert _validate_lesson_blocks({"blocks": []}) == []
    assert _validate_lesson_blocks("nope") == []


def test_block_types_match_frontend_schema():
    # Guards against silent drift from latzu-platform/src/types/lesson.ts.
    assert _LESSON_BLOCK_TYPES == {
        "content", "callout", "image", "divider",
        "quiz", "exercise", "reflection", "ai-interaction", "video", "code",
    }


# ─── _generate_lesson_blocks ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_generate_lesson_blocks_happy_path():
    fake = {
        "title": "Listas en Python",
        "key_concepts": ["listas", "indexing", "slicing"],
        "estimated_minutes": 12,
        "blocks": [
            {"type": "content", "markdown": "Las listas son colecciones ordenadas."},
            {"type": "callout", "variant": "tip", "body": "Empezá con ejemplos pequeños."},
            {"type": "quiz", "question": "¿Cómo se crea?", "options": ["[]", "{}", "()", "<>"], "correctIndex": 0},
            {"type": "reflection", "prompt": "¿Cuándo usarías una lista?"},
            {"type": "content", "markdown": "Resumen final."},
        ],
    }
    with patch("apps.ai.services.gemini.generate_json", AsyncMock(return_value=fake)):
        result = await _generate_lesson_blocks("Listas en Python", "Plan: Python", "")

    assert result["title"] == "Listas en Python"
    assert len(result["blocks"]) == 5
    assert result["key_concepts"] == ["listas", "indexing", "slicing"]
    assert result["estimated_minutes"] == 12
    assert {b["type"] for b in result["blocks"]} == {"content", "callout", "quiz", "reflection"}


@pytest.mark.asyncio
async def test_generate_lesson_blocks_filters_garbage():
    fake = {
        "title": "T",
        "blocks": [
            {"type": "content", "markdown": "ok"},
            {"type": "unknown_type", "x": 1},
            {"type": "callout"},  # missing required
            {"type": "exercise", "prompt": "do it"},
        ],
    }
    with patch("apps.ai.services.gemini.generate_json", AsyncMock(return_value=fake)):
        result = await _generate_lesson_blocks("T", "", "")
    assert [b["type"] for b in result["blocks"]] == ["content", "exercise"]


@pytest.mark.asyncio
async def test_generate_lesson_blocks_falls_back_on_llm_error():
    with patch("apps.ai.services.gemini.generate_json", AsyncMock(side_effect=RuntimeError("boom"))):
        result = await _generate_lesson_blocks("Topic", "", "")
    assert len(result["blocks"]) == 1
    assert result["blocks"][0]["type"] == "content"
    assert result["title"] == "Topic"


@pytest.mark.asyncio
async def test_generate_lesson_blocks_falls_back_on_non_dict():
    with patch("apps.ai.services.gemini.generate_json", AsyncMock(return_value="not a dict")):
        result = await _generate_lesson_blocks("Topic", "", "")
    assert len(result["blocks"]) == 1
    assert result["blocks"][0]["type"] == "content"


@pytest.mark.asyncio
async def test_generate_lesson_blocks_falls_back_when_all_blocks_invalid():
    fake = {"title": "T", "blocks": [{"type": "garbage"}]}
    with patch("apps.ai.services.gemini.generate_json", AsyncMock(return_value=fake)):
        result = await _generate_lesson_blocks("T", "", "")
    assert len(result["blocks"]) == 1
    assert result["blocks"][0]["type"] == "content"


@pytest.mark.asyncio
async def test_generate_lesson_blocks_estimates_minutes_when_missing():
    fake = {
        "title": "T",
        "blocks": [{"type": "content", "markdown": "x"}, {"type": "content", "markdown": "y"}],
    }
    with patch("apps.ai.services.gemini.generate_json", AsyncMock(return_value=fake)):
        result = await _generate_lesson_blocks("T", "", "")
    assert result["estimated_minutes"] >= 5


@pytest.mark.asyncio
async def test_generate_lesson_blocks_caps_key_concepts():
    fake = {
        "title": "T",
        "key_concepts": [f"c{i}" for i in range(20)],
        "blocks": [{"type": "content", "markdown": "x"}],
    }
    with patch("apps.ai.services.gemini.generate_json", AsyncMock(return_value=fake)):
        result = await _generate_lesson_blocks("T", "", "")
    assert len(result["key_concepts"]) == 7


# ─── generate_content_for_task dispatch ───────────────────────────────────────


@pytest.mark.asyncio
async def test_generate_content_for_task_lesson_uses_block_generator():
    """A task with content_type=lesson must route through _generate_lesson_blocks
    (interactive blocks), NOT the flat-markdown _generate_lesson."""
    task_props = {"title": "Listas", "contentType": "lesson", "planId": ""}
    block_fake = {"title": "Listas", "blocks": [{"type": "content", "markdown": "x"}], "key_concepts": [], "estimated_minutes": 5}

    with (
        patch(f"{SC_MODULE}.run_query", AsyncMock(side_effect=[
            [],  # get_content cache miss
            [{"props": task_props}],  # task lookup
        ])),
        patch(f"{SC_MODULE}.run_write", AsyncMock(return_value=None)),
        patch(f"{SC_MODULE}._generate_lesson_blocks", AsyncMock(return_value=block_fake)) as m_blocks,
        patch(f"{SC_MODULE}._generate_lesson", AsyncMock()) as m_flat,
    ):
        result = await generate_content_for_task("task-1", "user-1")

    m_blocks.assert_awaited_once()
    m_flat.assert_not_awaited()
    assert result["content_type"] == "lesson"
    assert result["blocks_generated"] == 1
    assert result["generated"] is True


@pytest.mark.asyncio
async def test_generate_content_for_task_reading_keeps_flat_markdown():
    task_props = {"title": "Pasaje", "contentType": "reading", "planId": ""}
    flat_fake = {"title": "Pasaje", "content": "# H\n\npárrafo", "key_concepts": [], "estimated_minutes": 6}

    with (
        patch(f"{SC_MODULE}.run_query", AsyncMock(side_effect=[
            [],  # cache miss
            [{"props": task_props}],
        ])),
        patch(f"{SC_MODULE}.run_write", AsyncMock(return_value=None)),
        patch(f"{SC_MODULE}._generate_lesson_blocks", AsyncMock()) as m_blocks,
        patch(f"{SC_MODULE}._generate_lesson", AsyncMock(return_value=flat_fake)) as m_flat,
    ):
        result = await generate_content_for_task("task-1", "user-1")

    m_flat.assert_awaited_once()
    m_blocks.assert_not_awaited()
    assert result["content_type"] == "reading"
    assert result["word_count"] >= 1


# ─── _fallback_lesson_block ───────────────────────────────────────────────────


def test_fallback_block_with_empty_markdown():
    out = _fallback_lesson_block("Tema", "")
    assert len(out["blocks"]) == 1
    assert out["blocks"][0]["type"] == "content"
    assert "Tema" in out["blocks"][0]["markdown"]
    assert out["estimated_minutes"] == 5


def test_fallback_block_with_markdown():
    md = "palabra " * 1500  # 1500 words
    out = _fallback_lesson_block("Tema", md)
    assert out["blocks"][0]["markdown"] == md
    # 1500 / 200 = 7.5 → round to 8
    assert out["estimated_minutes"] == 8
