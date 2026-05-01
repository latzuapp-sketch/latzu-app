"""Strawberry GraphQL types for the Entity API."""

from typing import Optional

import strawberry
from core.graphql_types import DeleteResult  # noqa: F401 — re-exported


@strawberry.type
class PropertyDefinition:
    name: str
    type: str
    required: bool
    description: str


@strawberry.input
class PropertyDefinitionInput:
    name: str
    type: str = "string"
    required: bool = False
    description: str = ""


@strawberry.type
class EntityTypeGQL:
    name: str
    description: str
    properties: list[PropertyDefinition]
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@strawberry.type
class EntityGQL:
    id: str
    entity_type: str
    properties: strawberry.scalars.JSON
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@strawberry.type
class EntityList:
    items: list[EntityGQL]
    total: int
    skip: int
    limit: int


@strawberry.type
class SubscriptionInfo:
    plan: str
    status: Optional[str] = None
    current_period_end: Optional[str] = None
    stripe_customer_id: Optional[str] = None


@strawberry.type
class EntityRelationshipGQL:
    """A directed relationship between two EntityInstance nodes."""
    from_id: str
    to_id: str
    relationship_type: str
    created_at: Optional[str] = None
    # Denormalised for convenience so callers don't need a second query
    from_entity_type: Optional[str] = None
    to_entity_type: Optional[str] = None


