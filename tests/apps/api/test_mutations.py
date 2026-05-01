"""Tests for apps.api.graphql.mutations — helpers and resolver guard logic."""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from apps.api.graphql.mutations import (
    CreateEntityInput,
    CreateEntityTypeInput,
    Mutation,
    UpdateEntityInput,
    UpdateEntityTypeInput,
    _now,
    _parse_props,
    _parse_props_def,
)
from apps.api.graphql.types import PropertyDefinitionInput


# ─── Pure helper tests ────────────────────────────────────────────────────────


class TestParsePropsdef:
    def test_parses_json_string(self):
        raw = json.dumps([{"name": "age", "type": "int", "required": True, "description": ""}])
        result = _parse_props_def(raw)
        assert len(result) == 1
        assert result[0].name == "age"
        assert result[0].type == "int"
        assert result[0].required is True

    def test_parses_list_of_dicts(self):
        raw = [{"name": "title", "type": "str", "required": False, "description": "A title"}]
        result = _parse_props_def(raw)
        assert result[0].name == "title"
        assert result[0].description == "A title"

    def test_returns_empty_list_for_none(self):
        assert _parse_props_def(None) == []

    def test_returns_empty_list_for_empty_list(self):
        assert _parse_props_def([]) == []

    def test_returns_empty_list_for_empty_json_array_string(self):
        assert _parse_props_def("[]") == []


class TestParseProps:
    def test_parses_json_string(self):
        raw = json.dumps({"name": "Alice", "age": 30})
        result = _parse_props(raw)
        assert result == {"name": "Alice", "age": 30}

    def test_returns_dict_unchanged(self):
        d = {"key": "value"}
        assert _parse_props(d) is d

    def test_returns_empty_dict_for_none(self):
        assert _parse_props(None) == {}

    def test_returns_empty_dict_for_empty_string_json(self):
        assert _parse_props("{}") == {}


class TestNow:
    def test_returns_isoformat_string(self):
        result = _now()
        # Must be parseable as a UTC datetime
        parsed = datetime.fromisoformat(result)
        assert parsed.tzinfo is not None


# ─── Mutation resolver tests (db mocked at module level) ─────────────────────

MUTATIONS_DB_PATCH = "apps.api.graphql.mutations"


class TestCreateEntityType:
    async def test_raises_if_type_already_exists(self):
        mutation = Mutation()
        existing_row = [{"name": "Person"}]

        with patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = existing_row
            with pytest.raises(ValueError, match="already exists"):
                await mutation.create_entity_type(
                    input=CreateEntityTypeInput(name="Person", description="A person type")
                )

    async def test_succeeds_when_type_is_new(self):
        mutation = Mutation()
        now_str = datetime.now(UTC).isoformat()
        created_row = [
            {
                "name": "Animal",
                "description": "An animal entity",
                "properties": "[]",
                "created_at": now_str,
                "updated_at": now_str,
            }
        ]

        with (
            patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{MUTATIONS_DB_PATCH}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.return_value = []   # type does not yet exist
            mock_write.return_value = created_row

            result = await mutation.create_entity_type(
                input=CreateEntityTypeInput(name="Animal", description="An animal entity")
            )

        assert result.name == "Animal"
        assert result.description == "An animal entity"
        assert result.properties == []

    async def test_persists_property_definitions(self):
        mutation = Mutation()
        now_str = datetime.now(UTC).isoformat()
        props_input = [PropertyDefinitionInput(name="speed", type="float", required=False, description="")]
        props_json = json.dumps([{"name": "speed", "type": "float", "required": False, "description": ""}])
        created_row = [
            {
                "name": "Vehicle",
                "description": "",
                "properties": props_json,
                "created_at": now_str,
                "updated_at": now_str,
            }
        ]

        with (
            patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{MUTATIONS_DB_PATCH}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.return_value = []
            mock_write.return_value = created_row

            result = await mutation.create_entity_type(
                input=CreateEntityTypeInput(name="Vehicle", properties=props_input)
            )

        assert len(result.properties) == 1
        assert result.properties[0].name == "speed"


class TestUpdateEntityType:
    async def test_raises_if_type_not_found(self):
        mutation = Mutation()
        with patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = []
            with pytest.raises(ValueError, match="not found"):
                await mutation.update_entity_type(
                    name="Ghost", input=UpdateEntityTypeInput(description="Updated")
                )

    async def test_updates_description_when_type_exists(self):
        mutation = Mutation()
        now_str = datetime.now(UTC).isoformat()
        updated_row = [
            {
                "name": "Person",
                "description": "Updated description",
                "properties": "[]",
                "created_at": now_str,
                "updated_at": now_str,
            }
        ]

        with (
            patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{MUTATIONS_DB_PATCH}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.return_value = [{"name": "Person"}]
            mock_write.return_value = updated_row

            result = await mutation.update_entity_type(
                name="Person",
                input=UpdateEntityTypeInput(description="Updated description"),
            )

        assert result.description == "Updated description"


class TestDeleteEntityType:
    async def test_raises_if_type_not_found(self):
        mutation = Mutation()
        with patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = []
            with pytest.raises(ValueError, match="not found"):
                await mutation.delete_entity_type(name="Ghost")

    async def test_raises_when_instances_exist(self):
        mutation = Mutation()

        async def side_effect(cypher, params=None):
            if "EntityType" in cypher and "RETURN t.name" in cypher:
                return [{"name": "Person"}]
            if "EntityInstance" in cypher and "count(e)" in cypher:
                return [{"cnt": 3}]
            return []

        with patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.side_effect = side_effect
            with pytest.raises(ValueError, match="instances exist"):
                await mutation.delete_entity_type(name="Person")

    async def test_deletes_type_with_no_instances(self):
        mutation = Mutation()

        async def side_effect(cypher, params=None):
            if "EntityType" in cypher and "RETURN t.name" in cypher:
                return [{"name": "Empty"}]
            if "count(e)" in cypher:
                return [{"cnt": 0}]
            return []

        with (
            patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{MUTATIONS_DB_PATCH}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.side_effect = side_effect
            mock_write.return_value = []

            result = await mutation.delete_entity_type(name="Empty")

        assert result.success is True
        assert "Empty" in result.message


class TestCreateEntity:
    async def test_raises_when_entity_type_not_found(self):
        mutation = Mutation()
        with patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = []
            with pytest.raises(ValueError, match="does not exist"):
                await mutation.create_entity(
                    input=CreateEntityInput(entity_type="Ghost", properties={"x": 1})
                )

    async def test_creates_entity_with_uuid(self):
        mutation = Mutation()
        now_str = datetime.now(UTC).isoformat()
        props = {"color": "red"}
        props_json = json.dumps(props)

        async def query_side_effect(cypher, params=None):
            # EntityType existence check
            return [{"name": "Color"}]

        created_row = [
            {
                "id": "fixed-uuid",
                "entity_type": "Color",
                "properties": props_json,
                "created_at": now_str,
                "updated_at": now_str,
            }
        ]

        with (
            patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{MUTATIONS_DB_PATCH}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.side_effect = query_side_effect
            mock_write.return_value = created_row

            result = await mutation.create_entity(
                input=CreateEntityInput(entity_type="Color", properties=props)
            )

        assert result.entity_type == "Color"
        assert result.properties == props


class TestUpdateEntity:
    async def test_raises_when_entity_not_found(self):
        mutation = Mutation()
        with patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = []
            with pytest.raises(ValueError, match="not found"):
                await mutation.update_entity(
                    id="non-existent", input=UpdateEntityInput(properties={"x": 1})
                )

    async def test_merges_new_props_into_existing(self):
        mutation = Mutation()
        now_str = datetime.now(UTC).isoformat()
        existing_props = {"color": "red", "size": "M"}
        new_props = {"size": "L", "weight": 10}
        merged = {**existing_props, **new_props}

        async def query_side_effect(cypher, params=None):
            return [{"properties": json.dumps(existing_props)}]

        updated_row = [
            {
                "id": "eid-1",
                "entity_type": "Shirt",
                "properties": json.dumps(merged),
                "created_at": now_str,
                "updated_at": now_str,
            }
        ]

        with (
            patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{MUTATIONS_DB_PATCH}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.side_effect = query_side_effect
            mock_write.return_value = updated_row

            result = await mutation.update_entity(
                id="eid-1", input=UpdateEntityInput(properties=new_props)
            )

        assert result.properties["size"] == "L"
        assert result.properties["color"] == "red"
        assert result.properties["weight"] == 10

    async def test_write_called_with_merged_json(self):
        """Verify run_write receives the fully merged properties JSON."""
        mutation = Mutation()
        now_str = datetime.now(UTC).isoformat()
        existing_props = {"a": 1}
        new_props = {"b": 2}
        merged = {"a": 1, "b": 2}

        async def query_side_effect(cypher, params=None):
            return [{"properties": json.dumps(existing_props)}]

        updated_row = [
            {
                "id": "eid-2",
                "entity_type": "Item",
                "properties": json.dumps(merged),
                "created_at": now_str,
                "updated_at": now_str,
            }
        ]

        with (
            patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{MUTATIONS_DB_PATCH}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.side_effect = query_side_effect
            mock_write.return_value = updated_row

            await mutation.update_entity(id="eid-2", input=UpdateEntityInput(properties=new_props))

        _, write_kwargs = mock_write.call_args
        written_props = json.loads(mock_write.call_args[0][1]["properties"])
        assert written_props == merged


class TestDeleteEntity:
    async def test_raises_when_entity_not_found(self):
        mutation = Mutation()
        with patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query:
            mock_query.return_value = []
            with pytest.raises(ValueError, match="not found"):
                await mutation.delete_entity(id="no-such-id")

    async def test_deletes_existing_entity(self):
        mutation = Mutation()
        with (
            patch(f"{MUTATIONS_DB_PATCH}.run_query", new_callable=AsyncMock) as mock_query,
            patch(f"{MUTATIONS_DB_PATCH}.run_write", new_callable=AsyncMock) as mock_write,
        ):
            mock_query.return_value = [{"id": "eid-3"}]
            mock_write.return_value = []

            result = await mutation.delete_entity(id="eid-3")

        assert result.success is True
        assert "eid-3" in result.message
