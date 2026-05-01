"""Tests for apps.ai.services.extraction — parse logic, classification, persistence."""

from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from apps.ai.models.extraction import ContentType, ExtractionRequest, ExtractionResult
from apps.ai.services.extraction import (
    _parse_result,
    classify_content,
    extract,
    extract_and_save,
    save_extraction,
)

EXTRACTION_MODULE = "apps.ai.services.extraction"


# ─── _parse_result (pure function) ───────────────────────────────────────────


class TestParseResult:
    def _raw(self, nodes=None, relationships=None, summary=""):
        return {
            "nodes": nodes or [],
            "relationships": relationships or [],
            "summary": summary,
        }

    def test_maps_node_fields_correctly(self):
        raw = self._raw(
            nodes=[{"id": "alice", "name": "Alice", "type": "Character", "content": "A hero"}]
        )
        result = _parse_result(raw, ContentType.NARRATIVE, "test-ref")
        assert len(result.nodes) == 1
        node = result.nodes[0]
        assert node.id == "alice"
        assert node.name == "Alice"
        assert node.type == "Character"
        assert node.content == "A hero"

    def test_assigns_uuid_fallback_when_node_id_missing(self):
        raw = self._raw(nodes=[{"name": "Unknown", "type": "Entity", "content": ""}])
        result = _parse_result(raw, ContentType.UNIVERSAL, "ref")
        assert len(result.nodes[0].id) > 0  # UUID-based id assigned

    def test_filters_relationships_with_unknown_source(self):
        raw = self._raw(
            nodes=[{"id": "a", "name": "A", "type": "T", "content": ""}],
            relationships=[{"source_id": "MISSING", "target_id": "a", "type": "RELATED_TO", "properties": {}}],
        )
        result = _parse_result(raw, ContentType.UNIVERSAL, "ref")
        assert len(result.relationships) == 0

    def test_filters_relationships_with_unknown_target(self):
        raw = self._raw(
            nodes=[{"id": "a", "name": "A", "type": "T", "content": ""}],
            relationships=[{"source_id": "a", "target_id": "MISSING", "type": "RELATED_TO", "properties": {}}],
        )
        result = _parse_result(raw, ContentType.UNIVERSAL, "ref")
        assert len(result.relationships) == 0

    def test_keeps_valid_relationships(self):
        raw = self._raw(
            nodes=[
                {"id": "a", "name": "A", "type": "T", "content": ""},
                {"id": "b", "name": "B", "type": "T", "content": ""},
            ],
            relationships=[{"source_id": "a", "target_id": "b", "type": "CONNECTS", "properties": {}}],
        )
        result = _parse_result(raw, ContentType.NARRATIVE, "ref")
        assert len(result.relationships) == 1
        assert result.relationships[0].source_id == "a"
        assert result.relationships[0].target_id == "b"

    def test_normalises_relationship_type_to_screaming_snake_case(self):
        raw = self._raw(
            nodes=[
                {"id": "x", "name": "X", "type": "T", "content": ""},
                {"id": "y", "name": "Y", "type": "T", "content": ""},
            ],
            relationships=[{"source_id": "x", "target_id": "y", "type": "related to", "properties": {}}],
        )
        result = _parse_result(raw, ContentType.UNIVERSAL, "ref")
        assert result.relationships[0].type == "RELATED_TO"

    def test_sets_summary_from_raw(self):
        raw = self._raw(summary="A great story")
        result = _parse_result(raw, ContentType.NARRATIVE, "src")
        assert result.summary == "A great story"

    def test_sets_source_ref(self):
        raw = self._raw()
        result = _parse_result(raw, ContentType.INFORMATIVE, "my-source-ref")
        assert result.source_ref == "my-source-ref"

    def test_empty_raw_returns_empty_result(self):
        result = _parse_result({}, ContentType.UNIVERSAL, "ref")
        assert result.nodes == []
        assert result.relationships == []
        assert result.summary == ""


# ─── classify_content ─────────────────────────────────────────────────────────


class TestClassifyContent:
    async def test_returns_universal_when_gemini_raises(self):
        with patch(f"{EXTRACTION_MODULE}.generate_json", new_callable=AsyncMock) as mock:
            mock.side_effect = RuntimeError("Gemini down")
            result = await classify_content("some text")
        assert result == ContentType.UNIVERSAL

    async def test_returns_narrative_from_valid_response(self):
        with patch(f"{EXTRACTION_MODULE}.generate_json", new_callable=AsyncMock) as mock:
            mock.return_value = {"type": "narrative"}
            result = await classify_content("Once upon a time...")
        assert result == ContentType.NARRATIVE

    async def test_returns_informative_from_valid_response(self):
        with patch(f"{EXTRACTION_MODULE}.generate_json", new_callable=AsyncMock) as mock:
            mock.return_value = {"type": "informative"}
            result = await classify_content("Step 1: Install Python.")
        assert result == ContentType.INFORMATIVE

    async def test_defaults_to_universal_when_type_key_missing(self):
        with patch(f"{EXTRACTION_MODULE}.generate_json", new_callable=AsyncMock) as mock:
            mock.return_value = {}
            result = await classify_content("anything")
        assert result == ContentType.UNIVERSAL

    async def test_only_sends_first_2000_chars_to_gemini(self):
        long_text = "x" * 5000
        with patch(f"{EXTRACTION_MODULE}.generate_json", new_callable=AsyncMock) as mock:
            mock.return_value = {"type": "universal"}
            await classify_content(long_text)
        prompt_arg = mock.call_args[0][0]
        assert "x" * 2001 not in prompt_arg


# ─── extract ─────────────────────────────────────────────────────────────────


class TestExtract:
    async def test_uses_hint_instead_of_classify_when_provided(self):
        request = ExtractionRequest(text="some text about history", hint=ContentType.NARRATIVE)

        with (
            patch(f"{EXTRACTION_MODULE}.classify_content", new_callable=AsyncMock) as mock_classify,
            patch(f"{EXTRACTION_MODULE}.generate_json", new_callable=AsyncMock) as mock_gen,
        ):
            mock_gen.return_value = {"nodes": [], "relationships": [], "summary": ""}
            result = await extract(request)

        mock_classify.assert_not_called()

    async def test_calls_classify_when_no_hint(self):
        request = ExtractionRequest(text="some text without a hint")

        with (
            patch(f"{EXTRACTION_MODULE}.classify_content", new_callable=AsyncMock) as mock_classify,
            patch(f"{EXTRACTION_MODULE}.generate_json", new_callable=AsyncMock) as mock_gen,
        ):
            mock_classify.return_value = ContentType.UNIVERSAL
            mock_gen.return_value = {"nodes": [], "relationships": [], "summary": ""}
            result = await extract(request)

        mock_classify.assert_awaited_once()

    async def test_returns_extraction_result(self):
        request = ExtractionRequest(text="Alice went to the market.", hint=ContentType.NARRATIVE)
        raw_response = {
            "nodes": [{"id": "alice", "name": "Alice", "type": "Character", "content": "Hero"}],
            "relationships": [],
            "summary": "Alice at market",
        }

        with patch(f"{EXTRACTION_MODULE}.generate_json", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = raw_response
            result = await extract(request)

        assert isinstance(result, ExtractionResult)
        assert len(result.nodes) == 1
        assert result.summary == "Alice at market"


# ─── save_extraction ─────────────────────────────────────────────────────────


class TestSaveExtraction:
    async def test_calls_run_write_once_per_node(self):
        from apps.ai.models.extraction import ExtractionResult, KnowledgeNode

        result = ExtractionResult(
            content_type=ContentType.NARRATIVE,
            nodes=[
                KnowledgeNode(id="n1", name="Node1", type="T", content="c1"),
                KnowledgeNode(id="n2", name="Node2", type="T", content="c2"),
            ],
            relationships=[],
            summary="",
            source_ref="src",
        )

        with (
            patch(f"{EXTRACTION_MODULE}.run_write", new_callable=AsyncMock) as mock_write,
            patch(f"{EXTRACTION_MODULE}.store_embedding", new_callable=AsyncMock),
        ):
            response = await save_extraction(result)

        assert mock_write.call_count == 2
        assert response.nodes_created == 2

    async def test_calls_run_write_for_each_relationship(self):
        from apps.ai.models.extraction import (
            ExtractionResult,
            KnowledgeNode,
            KnowledgeRelationship,
        )

        result = ExtractionResult(
            content_type=ContentType.UNIVERSAL,
            nodes=[
                KnowledgeNode(id="a", name="A", type="T", content=""),
                KnowledgeNode(id="b", name="B", type="T", content=""),
            ],
            relationships=[
                KnowledgeRelationship(source_id="a", target_id="b", type="RELATED_TO"),
            ],
            summary="",
            source_ref="src",
        )

        with (
            patch(f"{EXTRACTION_MODULE}.run_write", new_callable=AsyncMock) as mock_write,
            patch(f"{EXTRACTION_MODULE}.store_embedding", new_callable=AsyncMock),
        ):
            response = await save_extraction(result)

        # 2 node writes + 1 relationship write
        assert mock_write.call_count == 3
        assert response.relationships_created == 1

    async def test_embedding_failure_does_not_abort_save(self):
        from apps.ai.models.extraction import ExtractionResult, KnowledgeNode

        result = ExtractionResult(
            content_type=ContentType.UNIVERSAL,
            nodes=[KnowledgeNode(id="x", name="X", type="T", content="")],
            relationships=[],
            summary="",
            source_ref="src",
        )

        with (
            patch(f"{EXTRACTION_MODULE}.run_write", new_callable=AsyncMock),
            patch(f"{EXTRACTION_MODULE}.store_embedding", new_callable=AsyncMock) as mock_embed,
        ):
            mock_embed.side_effect = Exception("embedding API down")
            response = await save_extraction(result)

        assert response.nodes_created == 1
