"""GraphQL Query resolvers for the Entity API."""

import json
from typing import Optional

import strawberry

from apps.api.graphql.types import EntityGQL, EntityList, EntityRelationshipGQL, EntityTypeGQL, PropertyDefinition, SubscriptionInfo
from core.db import run_query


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


@strawberry.type
class Query:
    @strawberry.field(description="List all entity type definitions")
    async def entity_types(self) -> list[EntityTypeGQL]:
        rows = await run_query(
            "MATCH (t:EntityType) "
            "RETURN t.name AS name, t.description AS description, "
            "t.properties AS properties, t.created_at AS created_at, t.updated_at AS updated_at "
            "ORDER BY t.name"
        )
        return [
            EntityTypeGQL(
                name=r["name"],
                description=r.get("description", ""),
                properties=_parse_props_def(r.get("properties")),
                created_at=r.get("created_at"),
                updated_at=r.get("updated_at"),
            )
            for r in rows
        ]

    @strawberry.field(description="Get a single entity type by name")
    async def entity_type(self, name: str) -> Optional[EntityTypeGQL]:
        rows = await run_query(
            "MATCH (t:EntityType {name: $name}) "
            "RETURN t.name AS name, t.description AS description, "
            "t.properties AS properties, t.created_at AS created_at, t.updated_at AS updated_at",
            {"name": name},
        )
        if not rows:
            return None
        r = rows[0]
        return EntityTypeGQL(
            name=r["name"],
            description=r.get("description", ""),
            properties=_parse_props_def(r.get("properties")),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )

    @strawberry.field(description="List entity instances, optionally filtered by type")
    async def entities(
        self,
        entity_type: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> EntityList:
        if entity_type:
            count_rows = await run_query(
                "MATCH (e:EntityInstance {entity_type: $type}) RETURN count(e) AS cnt",
                {"type": entity_type},
            )
            rows = await run_query(
                "MATCH (e:EntityInstance {entity_type: $type}) "
                "RETURN e.id AS id, e.entity_type AS entity_type, "
                "e.properties AS properties, e.created_at AS created_at, e.updated_at AS updated_at "
                "ORDER BY e.created_at DESC SKIP $skip LIMIT $limit",
                {"type": entity_type, "skip": skip, "limit": limit},
            )
        else:
            count_rows = await run_query(
                "MATCH (e:EntityInstance) RETURN count(e) AS cnt"
            )
            rows = await run_query(
                "MATCH (e:EntityInstance) "
                "RETURN e.id AS id, e.entity_type AS entity_type, "
                "e.properties AS properties, e.created_at AS created_at, e.updated_at AS updated_at "
                "ORDER BY e.created_at DESC SKIP $skip LIMIT $limit",
                {"skip": skip, "limit": limit},
            )

        total = count_rows[0]["cnt"] if count_rows else 0
        items = [
            EntityGQL(
                id=r["id"],
                entity_type=r["entity_type"],
                properties=_parse_props(r.get("properties")),
                created_at=r.get("created_at"),
                updated_at=r.get("updated_at"),
            )
            for r in rows
        ]
        return EntityList(items=items, total=total, skip=skip, limit=limit)

    @strawberry.field(
        description="List all relationships for an entity (outgoing and incoming)"
    )
    async def entity_relationships(
        self,
        id: str,
        direction: Optional[str] = None,  # "outgoing" | "incoming" | None (both)
    ) -> list[EntityRelationshipGQL]:
        if direction == "outgoing":
            cypher = (
                "MATCH (a:EntityInstance {id: $id})-[r]->(b:EntityInstance) "
                "RETURN a.id AS from_id, a.entity_type AS from_type, "
                "type(r) AS rel_type, r.created_at AS created_at, "
                "b.id AS to_id, b.entity_type AS to_type"
            )
        elif direction == "incoming":
            cypher = (
                "MATCH (a:EntityInstance)-[r]->(b:EntityInstance {id: $id}) "
                "RETURN a.id AS from_id, a.entity_type AS from_type, "
                "type(r) AS rel_type, r.created_at AS created_at, "
                "b.id AS to_id, b.entity_type AS to_type"
            )
        else:
            cypher = (
                "MATCH (a:EntityInstance {id: $id})-[r]-(b:EntityInstance) "
                "RETURN "
                "CASE WHEN startNode(r) = a THEN a.id ELSE b.id END AS from_id, "
                "CASE WHEN startNode(r) = a THEN a.entity_type ELSE b.entity_type END AS from_type, "
                "type(r) AS rel_type, r.created_at AS created_at, "
                "CASE WHEN startNode(r) = a THEN b.id ELSE a.id END AS to_id, "
                "CASE WHEN startNode(r) = a THEN b.entity_type ELSE a.entity_type END AS to_type"
            )

        rows = await run_query(cypher, {"id": id})
        return [
            EntityRelationshipGQL(
                from_id=r["from_id"],
                to_id=r["to_id"],
                relationship_type=r["rel_type"],
                created_at=r.get("created_at"),
                from_entity_type=r.get("from_type"),
                to_entity_type=r.get("to_type"),
            )
            for r in rows
        ]

    @strawberry.field(description="Get the subscription/billing info for a user")
    async def user_subscription(self, user_id: str) -> SubscriptionInfo:
        rows = await run_query(
            "MATCH (u:User {id: $id}) "
            "RETURN u.plan AS plan, u.subscription_status AS status, "
            "       u.current_period_end AS current_period_end, "
            "       u.stripe_customer_id AS stripe_customer_id",
            {"id": user_id},
        )
        if not rows:
            return SubscriptionInfo(plan="free")
        r = rows[0]
        return SubscriptionInfo(
            plan=r.get("plan") or "free",
            status=r.get("status"),
            current_period_end=r.get("current_period_end"),
            stripe_customer_id=r.get("stripe_customer_id"),
        )

    @strawberry.field(description="Get a single entity instance by ID")
    async def entity(self, id: str) -> Optional[EntityGQL]:
        rows = await run_query(
            "MATCH (e:EntityInstance {id: $id}) "
            "RETURN e.id AS id, e.entity_type AS entity_type, "
            "e.properties AS properties, e.created_at AS created_at, e.updated_at AS updated_at",
            {"id": id},
        )
        if not rows:
            return None
        r = rows[0]
        return EntityGQL(
            id=r["id"],
            entity_type=r["entity_type"],
            properties=_parse_props(r.get("properties")),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
        )
