"""GraphQL Mutation resolvers for the Entity API."""

import json
import uuid
from datetime import UTC, datetime
from typing import Optional

import strawberry

from apps.api.graphql.types import (
    DeleteResult,
    EntityGQL,
    EntityRelationshipGQL,
    EntityTypeGQL,
    PropertyDefinition,
    PropertyDefinitionInput,
)
from core.db import run_query, run_write


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _parse_props_def(raw) -> list[PropertyDefinition]:
    if isinstance(raw, str):
        items = json.loads(raw)
    else:
        items = raw or []
    return [PropertyDefinition(**p) for p in items]


def _parse_props(raw) -> dict:
    if isinstance(raw, str):
        return json.loads(raw)
    return raw or {}


# ─── Entity Type mutations ────────────────────────────────────────────────────

@strawberry.input
class CreateEntityTypeInput:
    name: str
    description: str = ""
    properties: list[PropertyDefinitionInput] = strawberry.field(default_factory=list)


@strawberry.input
class UpdateEntityTypeInput:
    description: Optional[str] = None
    properties: Optional[list[PropertyDefinitionInput]] = None


@strawberry.input
class CreateEntityInput:
    entity_type: str
    properties: strawberry.scalars.JSON = strawberry.field(default_factory=dict)


@strawberry.input
class UpdateEntityInput:
    properties: strawberry.scalars.JSON


@strawberry.type
class Mutation:
    @strawberry.mutation(description="Define a new entity type (dynamic schema)")
    async def create_entity_type(self, input: CreateEntityTypeInput) -> EntityTypeGQL:
        existing = await run_query(
            "MATCH (t:EntityType {name: $name}) RETURN t.name AS name",
            {"name": input.name},
        )
        if existing:
            raise ValueError(f"EntityType '{input.name}' already exists.")

        now = _now()
        props_json = json.dumps([
            {"name": p.name, "type": p.type, "required": p.required, "description": p.description}
            for p in input.properties
        ])

        rows = await run_write(
            "CREATE (t:EntityType {name: $name, description: $description, "
            "properties: $properties, created_at: $now, updated_at: $now}) "
            "RETURN t.name AS name, t.description AS description, "
            "t.properties AS properties, t.created_at AS created_at, t.updated_at AS updated_at",
            {"name": input.name, "description": input.description, "properties": props_json, "now": now},
        )
        r = rows[0]
        return EntityTypeGQL(
            name=r["name"],
            description=r.get("description", ""),
            properties=_parse_props_def(r.get("properties")),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )

    @strawberry.mutation(description="Update an existing entity type's description or properties")
    async def update_entity_type(self, name: str, input: UpdateEntityTypeInput) -> EntityTypeGQL:
        existing = await run_query(
            "MATCH (t:EntityType {name: $name}) RETURN t.name AS name",
            {"name": name},
        )
        if not existing:
            raise ValueError(f"EntityType '{name}' not found.")

        now = _now()
        set_clauses = ["t.updated_at = $now"]
        params: dict = {"name": name, "now": now}

        if input.description is not None:
            set_clauses.append("t.description = $description")
            params["description"] = input.description

        if input.properties is not None:
            set_clauses.append("t.properties = $properties")
            params["properties"] = json.dumps([
                {"name": p.name, "type": p.type, "required": p.required, "description": p.description}
                for p in input.properties
            ])

        rows = await run_write(
            f"MATCH (t:EntityType {{name: $name}}) SET {', '.join(set_clauses)} "
            "RETURN t.name AS name, t.description AS description, "
            "t.properties AS properties, t.created_at AS created_at, t.updated_at AS updated_at",
            params,
        )
        r = rows[0]
        return EntityTypeGQL(
            name=r["name"],
            description=r.get("description", ""),
            properties=_parse_props_def(r.get("properties")),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )

    @strawberry.mutation(description="Delete an entity type (fails if instances exist)")
    async def delete_entity_type(self, name: str) -> DeleteResult:
        existing = await run_query(
            "MATCH (t:EntityType {name: $name}) RETURN t.name AS name",
            {"name": name},
        )
        if not existing:
            raise ValueError(f"EntityType '{name}' not found.")

        count = await run_query(
            "MATCH (e:EntityInstance {entity_type: $name}) RETURN count(e) AS cnt",
            {"name": name},
        )
        if count and count[0]["cnt"] > 0:
            raise ValueError(
                f"Cannot delete EntityType '{name}': {count[0]['cnt']} instances exist."
            )

        await run_write(
            "MATCH (t:EntityType {name: $name}) DELETE t",
            {"name": name},
        )
        return DeleteResult(success=True, message=f"EntityType '{name}' deleted.")

    # ─── Entity instance mutations ────────────────────────────────────────────

    @strawberry.mutation(description="Create a new entity instance")
    async def create_entity(self, input: CreateEntityInput) -> EntityGQL:
        type_exists = await run_query(
            "MATCH (t:EntityType {name: $name}) RETURN t.name AS name",
            {"name": input.entity_type},
        )
        if not type_exists:
            raise ValueError(
                f"EntityType '{input.entity_type}' does not exist. Create it first."
            )

        entity_id = str(uuid.uuid4())
        now = _now()
        props_json = json.dumps(input.properties)

        # Neo4j labels cannot be parameterised, so we interpolate the type name
        # directly. Backtick-escape it to handle any special characters safely.
        safe_label = input.entity_type.replace("`", "``")
        rows = await run_write(
            f"CREATE (e:EntityInstance:`{safe_label}` {{id: $id, entity_type: $entity_type, "
            "properties: $properties, created_at: $now, updated_at: $now}) "
            "RETURN e.id AS id, e.entity_type AS entity_type, "
            "e.properties AS properties, e.created_at AS created_at, e.updated_at AS updated_at",
            {"id": entity_id, "entity_type": input.entity_type, "properties": props_json, "now": now},
        )
        r = rows[0]
        return EntityGQL(
            id=r["id"],
            entity_type=r["entity_type"],
            properties=_parse_props(r.get("properties")),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )

    @strawberry.mutation(description="Update (merge) an entity instance's properties")
    async def update_entity(self, id: str, input: UpdateEntityInput) -> EntityGQL:
        rows = await run_query(
            "MATCH (e:EntityInstance {id: $id}) RETURN e.properties AS properties",
            {"id": id},
        )
        if not rows:
            raise ValueError(f"Entity '{id}' not found.")

        raw = rows[0].get("properties", "{}")
        existing_props = json.loads(raw) if isinstance(raw, str) else (raw or {})
        merged = {**existing_props, **input.properties}
        now = _now()

        updated = await run_write(
            "MATCH (e:EntityInstance {id: $id}) "
            "SET e.properties = $properties, e.updated_at = $now "
            "RETURN e.id AS id, e.entity_type AS entity_type, "
            "e.properties AS properties, e.created_at AS created_at, e.updated_at AS updated_at",
            {"id": id, "properties": json.dumps(merged), "now": now},
        )
        r = updated[0]
        return EntityGQL(
            id=r["id"],
            entity_type=r["entity_type"],
            properties=_parse_props(r.get("properties")),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )

    @strawberry.mutation(description="Delete an entity instance by ID")
    async def delete_entity(self, id: str) -> DeleteResult:
        rows = await run_query(
            "MATCH (e:EntityInstance {id: $id}) RETURN e.id AS id",
            {"id": id},
        )
        if not rows:
            raise ValueError(f"Entity '{id}' not found.")

        await run_write(
            "MATCH (e:EntityInstance {id: $id}) DETACH DELETE e",
            {"id": id},
        )
        return DeleteResult(success=True, message=f"Entity '{id}' deleted.")

    # ─── Relationship mutations ───────────────────────────────────────────────

    @strawberry.mutation(
        description="Create a directed relationship between two entity instances. "
        "relationship_type should be UPPER_SNAKE_CASE (e.g. WORKS_AT, AUTHORED, PART_OF)."
    )
    async def create_entity_relationship(
        self,
        from_id: str,
        to_id: str,
        relationship_type: str,
    ) -> EntityRelationshipGQL:
        # Validate both entities exist
        both = await run_query(
            "MATCH (a:EntityInstance {id: $from_id}), (b:EntityInstance {id: $to_id}) "
            "RETURN a.id AS aid, a.entity_type AS atype, b.id AS bid, b.entity_type AS btype",
            {"from_id": from_id, "to_id": to_id},
        )
        if not both:
            raise ValueError(
                f"One or both entities not found: '{from_id}', '{to_id}'."
            )

        rel_type = relationship_type.upper().replace(" ", "_")
        now = _now()

        # APOC-free dynamic relationship via string interpolation in Cypher
        await run_write(
            f"MATCH (a:EntityInstance {{id: $from_id}}), (b:EntityInstance {{id: $to_id}}) "
            f"MERGE (a)-[r:{rel_type}]->(b) "
            "SET r.created_at = $now",
            {"from_id": from_id, "to_id": to_id, "now": now},
        )

        row = both[0]
        return EntityRelationshipGQL(
            from_id=from_id,
            to_id=to_id,
            relationship_type=rel_type,
            created_at=now,
            from_entity_type=row["atype"],
            to_entity_type=row["btype"],
        )

    @strawberry.mutation(
        description="Delete a specific directed relationship between two entity instances."
    )
    async def delete_entity_relationship(
        self,
        from_id: str,
        to_id: str,
        relationship_type: str,
    ) -> DeleteResult:
        rel_type = relationship_type.upper().replace(" ", "_")
        await run_write(
            f"MATCH (a:EntityInstance {{id: $from_id}})-[r:{rel_type}]->(b:EntityInstance {{id: $to_id}}) "
            "DELETE r",
            {"from_id": from_id, "to_id": to_id},
        )
        return DeleteResult(
            success=True,
            message=f"Relationship {rel_type} from '{from_id}' to '{to_id}' deleted.",
        )
