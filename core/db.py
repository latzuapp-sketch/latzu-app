"""Neo4j async driver — singleton used by both services."""

import logging
from contextlib import asynccontextmanager
from typing import Any

from neo4j import AsyncDriver, AsyncGraphDatabase, AsyncSession, READ_ACCESS, WRITE_ACCESS
from neo4j.exceptions import SessionExpired, ServiceUnavailable

from core.config import get_settings

logger = logging.getLogger(__name__)

_driver: AsyncDriver | None = None


async def connect() -> None:
    global _driver
    settings = get_settings()
    _driver = AsyncGraphDatabase.driver(
        settings.neo4j_uri,
        auth=(settings.neo4j_username, settings.neo4j_password),
        # Check pooled connections for liveness before handing them out.
        # Prevents SessionExpired errors when the Aura server closes idle sockets.
        liveness_check_timeout=30,
        # Keep the pool small — Aura free tier limits concurrent connections.
        max_connection_pool_size=10,
        connection_timeout=30,
    )
    await _driver.verify_connectivity()
    logger.info("Connected to Neo4j at %s", settings.neo4j_uri)


async def disconnect() -> None:
    global _driver
    if _driver:
        await _driver.close()
        _driver = None
        logger.info("Disconnected from Neo4j")


def get_driver() -> AsyncDriver:
    if _driver is None:
        raise RuntimeError("Neo4j driver not initialised. Call connect() first.")
    return _driver


@asynccontextmanager
async def get_session(access_mode: str = READ_ACCESS) -> AsyncSession:
    async with get_driver().session(default_access_mode=access_mode) as session:
        yield session


async def run_query(
    cypher: str,
    parameters: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Execute a Cypher query and return all records as plain dicts.

    Retries once on SessionExpired / ServiceUnavailable — these are transient
    errors caused by stale pooled connections (common with Neo4j Aura free tier
    after a period of inactivity).
    """
    for attempt in range(2):
        try:
            async with get_session() as session:
                result = await session.run(cypher, parameters or {})
                return await result.data()
        except (SessionExpired, ServiceUnavailable) as exc:
            if attempt == 0:
                logger.warning("Transient Neo4j error, retrying: %s", exc)
                continue
            raise


async def run_write(
    cypher: str,
    parameters: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Execute a write Cypher query inside an explicit write transaction.

    Retries once on SessionExpired / ServiceUnavailable (same rationale as
    run_query).
    """
    for attempt in range(2):
        try:
            async with get_session(WRITE_ACCESS) as session:
                return await session.execute_write(_write_tx, cypher, parameters or {})
        except (SessionExpired, ServiceUnavailable) as exc:
            if attempt == 0:
                logger.warning("Transient Neo4j error, retrying: %s", exc)
                continue
            raise


async def _write_tx(tx, cypher: str, parameters: dict[str, Any]) -> list[dict[str, Any]]:
    result = await tx.run(cypher, parameters)
    return await result.data()


async def run_write_autocommit(
    cypher: str,
    parameters: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Execute a write query in an auto-commit session (required for DDL statements)."""
    for attempt in range(2):
        try:
            async with get_session(WRITE_ACCESS) as session:
                result = await session.run(cypher, parameters or {})
                return await result.data()
        except (SessionExpired, ServiceUnavailable) as exc:
            if attempt == 0:
                logger.warning("Transient Neo4j error, retrying: %s", exc)
                continue
            raise


async def ensure_constraints() -> None:
    """Create baseline Neo4j constraints and indexes on first run."""
    statements = [
        # Entity schema types
        "CREATE CONSTRAINT entity_type_name IF NOT EXISTS "
        "FOR (n:EntityType) REQUIRE n.name IS UNIQUE",
        # Entity instances — composite uniqueness enforced by application
        "CREATE INDEX entity_instance_type IF NOT EXISTS "
        "FOR (n:EntityInstance) ON (n.entity_type)",
        # Users
        "CREATE CONSTRAINT user_email IF NOT EXISTS "
        "FOR (u:User) REQUIRE u.email IS UNIQUE",
        # Chat sessions
        "CREATE CONSTRAINT session_id IF NOT EXISTS "
        "FOR (s:ChatSession) REQUIRE s.session_id IS UNIQUE",
        # Chat sessions — fast per-user listing
        "CREATE INDEX chat_session_user IF NOT EXISTS "
        "FOR (s:ChatSession) ON (s.user_id)",
        # Knowledge nodes — unique ID (MERGE patterns rely on this)
        "CREATE CONSTRAINT knowledge_node_id IF NOT EXISTS "
        "FOR (n:KnowledgeNode) REQUIRE n.id IS UNIQUE",
        # Knowledge nodes — type filter
        "CREATE INDEX knowledge_node_type IF NOT EXISTS "
        "FOR (n:KnowledgeNode) ON (n.type)",
        # Knowledge nodes — per-user scoping
        "CREATE INDEX knowledge_node_user IF NOT EXISTS "
        "FOR (n:KnowledgeNode) ON (n.user_id)",
        # Knowledge nodes — visibility filter (public/private)
        "CREATE INDEX knowledge_node_visibility IF NOT EXISTS "
        "FOR (n:KnowledgeNode) ON (n.visibility)",
        # Knowledge nodes — composite user+visibility (most common access pattern)
        "CREATE INDEX knowledge_node_user_visibility IF NOT EXISTS "
        "FOR (n:KnowledgeNode) ON (n.user_id, n.visibility)",
        # Knowledge nodes — auto-classifier filters (chips on /brain)
        "CREATE INDEX knowledge_node_auto_category IF NOT EXISTS "
        "FOR (n:KnowledgeNode) ON (n.auto_category)",
        "CREATE INDEX knowledge_node_auto_domain IF NOT EXISTS "
        "FOR (n:KnowledgeNode) ON (n.auto_domain)",
        "CREATE INDEX knowledge_node_auto_version IF NOT EXISTS "
        "FOR (n:KnowledgeNode) ON (n.auto_tags_version)",
        # UserContext — unified mental model (replaces UserMemory + UserModel)
        "CREATE CONSTRAINT user_context_user IF NOT EXISTS "
        "FOR (m:UserContext) REQUIRE m.user_id IS UNIQUE",
        # WhatsApp — fast lookup by phone number
        "CREATE INDEX user_phone_number IF NOT EXISTS "
        "FOR (u:User) ON (u.phone_number)",
        # Interaction events — unique ID
        "CREATE CONSTRAINT interaction_event_id IF NOT EXISTS "
        "FOR (e:InteractionEvent) REQUIRE e.id IS UNIQUE",
        # Interaction events — per-user listing and filtering
        "CREATE INDEX interaction_event_user IF NOT EXISTS "
        "FOR (e:InteractionEvent) ON (e.user_id)",
        # Interaction events — time-range queries
        "CREATE INDEX interaction_event_timestamp IF NOT EXISTS "
        "FOR (e:InteractionEvent) ON (e.timestamp)",
        # AgentAction — unified output type (replaces AgentIntent + FocusSignal)
        "CREATE CONSTRAINT agent_action_id IF NOT EXISTS "
        "FOR (a:AgentAction) REQUIRE a.id IS UNIQUE",
        "CREATE INDEX agent_action_user IF NOT EXISTS "
        "FOR (a:AgentAction) ON (a.user_id)",
        "CREATE INDEX agent_action_status IF NOT EXISTS "
        "FOR (a:AgentAction) ON (a.status)",
        "CREATE INDEX agent_action_visibility IF NOT EXISTS "
        "FOR (a:AgentAction) ON (a.visibility)",
        "CREATE INDEX agent_action_deliver_at IF NOT EXISTS "
        "FOR (a:AgentAction) ON (a.deliver_at)",
        # Reflection counter — one per user
        "CREATE CONSTRAINT reflection_counter_user IF NOT EXISTS "
        "FOR (c:ReflectionCounter) REQUIRE c.user_id IS UNIQUE",
        # LifeArea — unique per user+name
        "CREATE INDEX life_area_user IF NOT EXISTS "
        "FOR (a:LifeArea) ON (a.user_id)",
        # PlanHealth — one per plan, indexed by user for bulk queries
        "CREATE CONSTRAINT plan_health_id IF NOT EXISTS "
        "FOR (h:PlanHealth) REQUIRE h.id IS UNIQUE",
        "CREATE INDEX plan_health_plan IF NOT EXISTS "
        "FOR (h:PlanHealth) ON (h.plan_id)",
        "CREATE INDEX plan_health_user IF NOT EXISTS "
        "FOR (h:PlanHealth) ON (h.user_id)",
        # AgentSummary — one per (agent_name, user_id), fast lookup
        "CREATE INDEX agent_summary_user IF NOT EXISTS "
        "FOR (s:AgentSummary) ON (s.user_id)",
        "CREATE INDEX agent_summary_updated IF NOT EXISTS "
        "FOR (s:AgentSummary) ON (s.updated_at)",
        # GoalNode — unique ID + per-user listing + status filter
        "CREATE CONSTRAINT goal_node_id IF NOT EXISTS "
        "FOR (g:GoalNode) REQUIRE g.id IS UNIQUE",
        "CREATE INDEX goal_node_user IF NOT EXISTS "
        "FOR (g:GoalNode) ON (g.user_id)",
        "CREATE INDEX goal_node_status IF NOT EXISTS "
        "FOR (g:GoalNode) ON (g.status)",
    ]
    for stmt in statements:
        try:
            await run_write_autocommit(stmt)
        except Exception as exc:
            logger.warning("Constraint/index creation skipped: %s | %s", stmt[:60], exc)
