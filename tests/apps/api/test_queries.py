"""Tests for apps.api.graphql.queries — Query resolver logic with mocked db."""

import json
from unittest.mock import AsyncMock, call, patch

import pytest

from apps.api.graphql.queries import Query, _parse_props, _parse_props_def

QUERIES_DB_PATCH = "apps.api.graphql.queries"


# ─── Helper function tests ────────────────────────────────────────────────────


class TestParsePropsdef:
    def test_json_string_to_property_definitions(self):
        raw = json.dumps([{"name": "score", "type": "float", "required": True, "description": ""}])
        defs = _parse_props_def(raw)
        assert len(defs) == 1
        assert defs[0].name == "score"
        assert defs[0].required is True

    def test_list_input_passthrough(self):
        raw = [{"name": "x", "type": "int", "required": False, "description": "coord"}]
        defs = _parse_props_def(raw)
        assert defs[0].type == "int"

    def test_none_returns_empty_list(self):
        assert _parse_props_def(None) == []

    def test_empty_list_returns_empty_list(self):
        assert _parse_props_def([]) == []


class TestParseProps:
    def test_json_string_parsed_to_dict(self):
        raw = json.dumps({"key": "value", "num": 42})
        result = _parse_props(raw)
        assert result == {"key": "value", "num": 42}

    def test_dict_returned_unchanged(self):
        d = {"a": 1}
        assert _parse_props(d) is d

    def test_none_returns_empty_dict(self):
        assert _parse_props(None) == {}


# ─── Query resolver tests ─────────────────────────────────────────────────────


class TestEntityTypesQuery:
    async def test_returns_empty_list_when_no_types(self):
        query = Query()
        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = []
            result = await query.entity_types()
        assert result == []

    async def test_maps_rows_to_entity_type_gql(self):
        query = Query()
        rows = [
            {
                "name": "Person",
                "description": "A human being",
                "properties": "[]",
                "created_at": "2024-01-01T00:00:00",
                "updated_at": "2024-01-01T00:00:00",
            },
            {
                "name": "Product",
                "description": "A product",
                "properties": json.dumps([
                    {"name": "price", "type": "float", "required": True, "description": ""}
                ]),
                "created_at": "2024-01-02T00:00:00",
                "updated_at": "2024-01-02T00:00:00",
            },
        ]

        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = rows
            result = await query.entity_types()

        assert len(result) == 2
        assert result[0].name == "Person"
        assert result[0].description == "A human being"
        assert result[0].properties == []
        assert result[1].name == "Product"
        assert len(result[1].properties) == 1
        assert result[1].properties[0].name == "price"

    async def test_description_defaults_to_empty_string_when_missing(self):
        query = Query()
        rows = [{"name": "Bare", "properties": None, "created_at": None, "updated_at": None}]
        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = rows
            result = await query.entity_types()
        assert result[0].description == ""


class TestEntityTypeQuery:
    async def test_returns_none_when_not_found(self):
        query = Query()
        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = []
            result = await query.entity_type(name="Ghost")
        assert result is None

    async def test_returns_entity_type_when_found(self):
        query = Query()
        rows = [
            {
                "name": "Animal",
                "description": "Any animal",
                "properties": "[]",
                "created_at": "2024-03-01T00:00:00",
                "updated_at": "2024-03-01T00:00:00",
            }
        ]
        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = rows
            result = await query.entity_type(name="Animal")
        assert result is not None
        assert result.name == "Animal"

    async def test_passes_name_parameter_to_cypher(self):
        query = Query()
        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = []
            await query.entity_type(name="TargetType")
        _, kwargs = mock.call_args
        passed_params = mock.call_args[0][1]
        assert passed_params.get("name") == "TargetType"


class TestEntitiesQuery:
    async def test_returns_empty_entity_list_when_no_results(self):
        query = Query()
        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = []
            result = await query.entities()
        assert result.items == []
        assert result.total == 0

    async def test_filters_by_entity_type_when_provided(self):
        query = Query()
        count_row = [{"cnt": 2}]
        item_rows = [
            {
                "id": "e1",
                "entity_type": "Dog",
                "properties": "{}",
                "created_at": "2024-01-01T00:00:00",
                "updated_at": "2024-01-01T00:00:00",
            },
            {
                "id": "e2",
                "entity_type": "Dog",
                "properties": "{}",
                "created_at": "2024-01-02T00:00:00",
                "updated_at": "2024-01-02T00:00:00",
            },
        ]

        call_count = 0

        async def side_effect(cypher, params=None):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return count_row
            return item_rows

        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.side_effect = side_effect
            result = await query.entities(entity_type="Dog")

        assert result.total == 2
        assert len(result.items) == 2
        assert all(item.entity_type == "Dog" for item in result.items)

    async def test_uses_skip_and_limit_params(self):
        query = Query()
        call_n = 0

        async def side_effect(cypher, params=None):
            nonlocal call_n
            call_n += 1
            if call_n == 1:
                return [{"cnt": 0}]
            return []

        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.side_effect = side_effect
            result = await query.entities(skip=10, limit=5)

        assert result.skip == 10
        assert result.limit == 5

    async def test_total_is_zero_when_count_row_missing(self):
        query = Query()
        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = []
            result = await query.entities()
        assert result.total == 0

    async def test_maps_rows_to_entity_gql(self):
        query = Query()
        props = {"name": "Buddy"}
        rows_with_count = [{"cnt": 1}]
        item_rows = [
            {
                "id": "dog-1",
                "entity_type": "Dog",
                "properties": json.dumps(props),
                "created_at": "2024-01-01T00:00:00",
                "updated_at": "2024-01-01T00:00:00",
            }
        ]
        call_n = 0

        async def side_effect(cypher, params=None):
            nonlocal call_n
            call_n += 1
            return rows_with_count if call_n == 1 else item_rows

        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.side_effect = side_effect
            result = await query.entities(entity_type="Dog")

        assert result.items[0].id == "dog-1"
        assert result.items[0].properties == props


class TestEntityQuery:
    async def test_returns_none_when_not_found(self):
        query = Query()
        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = []
            result = await query.entity(id="missing-id")
        assert result is None

    async def test_returns_entity_when_found(self):
        query = Query()
        props = {"color": "blue"}
        rows = [
            {
                "id": "eid-1",
                "entity_type": "Car",
                "properties": json.dumps(props),
                "created_at": "2024-01-01T00:00:00",
                "updated_at": "2024-01-01T00:00:00",
            }
        ]
        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = rows
            result = await query.entity(id="eid-1")

        assert result is not None
        assert result.id == "eid-1"
        assert result.entity_type == "Car"
        assert result.properties == props

    async def test_passes_id_to_cypher(self):
        query = Query()
        with patch(f"{QUERIES_DB_PATCH}.run_query", new_callable=AsyncMock) as mock:
            mock.return_value = []
            await query.entity(id="target-id")
        passed_params = mock.call_args[0][1]
        assert passed_params.get("id") == "target-id"
