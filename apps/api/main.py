import logging
from contextlib import asynccontextmanager

import socketio
import strawberry
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from strawberry.fastapi import GraphQLRouter

from apps.api.graphql.mutations import Mutation
from apps.api.graphql.queries import Query
from apps.api.routers.auth import router as auth_router
from apps.api.routers.whatsapp import router as whatsapp_router
from core.auth import get_context
from core.config import get_settings
from core.db import connect as db_connect, disconnect as db_disconnect, ensure_constraints, run_query, run_write
from core.logging import setup_logging

logger = logging.getLogger(__name__)

schema = strawberry.Schema(query=Query, mutation=Mutation)


# ─── Entity type seeds ────────────────────────────────────────────────────────

import json
from datetime import UTC, datetime


SEED_ENTITY_TYPES = [
    {
        "name": "ActionPlan",
        "description": "User action or study plan with linked tasks",
        "properties": [
            {"name": "title",       "type": "string",  "required": True,  "description": "Plan title"},
            {"name": "description", "type": "string",  "required": False, "description": "Optional description"},
            {"name": "goal",        "type": "string",  "required": True,  "description": "Main goal/objective of the plan"},
            {"name": "type",        "type": "string",  "required": True,  "description": "study | action"},
            {"name": "status",      "type": "string",  "required": True,  "description": "active | completed | paused"},
            {"name": "dueDate",     "type": "string",  "required": False, "description": "YYYY-MM-DD"},
            {"name": "userId",      "type": "string",  "required": True,  "description": "Owner user ID"},
            {"name": "aiGenerated", "type": "boolean", "required": False, "description": "Created with AI assistance"},
        ],
    },
    {
        "name": "PlanningTask",
        "description": "Individual task linked to a planning session or action plan",
        "properties": [
            {"name": "title",         "type": "string",  "required": True,  "description": "Task title"},
            {"name": "description",   "type": "string",  "required": False, "description": "Task details or notes"},
            {"name": "status",        "type": "string",  "required": True,  "description": "todo | in_progress | done"},
            {"name": "priority",      "type": "string",  "required": False, "description": "low | medium | high (default: medium)"},
            {"name": "dueDate",       "type": "string",  "required": False, "description": "YYYY-MM-DD"},
            {"name": "dueTime",       "type": "string",  "required": False, "description": "HH:mm (24h)"},
            {"name": "category",      "type": "string",  "required": False, "description": "task | lesson | reminder (default: task)"},
            {"name": "planId",        "type": "string",  "required": False, "description": "Parent ActionPlan ID"},
            {"name": "lessonRef",     "type": "string",  "required": False, "description": "Linked lesson or course ID"},
            {"name": "googleEventId", "type": "string",  "required": False, "description": "Google Calendar event ID"},
            {"name": "source",        "type": "string",  "required": False, "description": "manual | ai | plan | calendar | system"},
            {"name": "labels",        "type": "array",   "required": False, "description": "Task labels/tags"},
            {"name": "assigneeUserId", "type": "string", "required": False, "description": "Responsible user ID"},
            {"name": "assigneeName",  "type": "string",  "required": False, "description": "Responsible display name"},
            {"name": "estimateMinutes", "type": "number", "required": False, "description": "Estimated effort in minutes"},
            {"name": "spentMinutes",  "type": "number",  "required": False, "description": "Tracked effort in minutes"},
            {"name": "rank",          "type": "number",  "required": False, "description": "Board ordering value"},
            {"name": "parentTaskId",  "type": "string",  "required": False, "description": "Parent task ID for subtasks"},
            {"name": "blockedBy",     "type": "array",   "required": False, "description": "Blocking task IDs"},
            {"name": "acceptanceCriteria", "type": "string", "required": False, "description": "Definition of done"},
            {"name": "createdBy",     "type": "string",  "required": False, "description": "user | ai | system"},
            {"name": "updatedAt",     "type": "string",  "required": False, "description": "Last update timestamp"},
            {"name": "userId",        "type": "string",  "required": True,  "description": "Owner user ID"},
        ],
    },
]


async def seed_entity_types() -> None:
    """Ensure core entity types exist in Neo4j. Idempotent — skips if already present."""
    now = datetime.now(UTC).isoformat()
    for entity_type in SEED_ENTITY_TYPES:
        existing = await run_query(
            "MATCH (t:EntityType {name: $name}) RETURN t.name AS name",
            {"name": entity_type["name"]},
        )
        if existing:
            continue
        props_json = json.dumps(entity_type["properties"])
        await run_write(
            "CREATE (t:EntityType {name: $name, description: $description, "
            "properties: $properties, created_at: $now, updated_at: $now})",
            {
                "name": entity_type["name"],
                "description": entity_type["description"],
                "properties": props_json,
                "now": now,
            },
        )
        logger.info("Seeded entity type: %s", entity_type["name"])


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    await db_connect()
    await ensure_constraints()
    await seed_entity_types()
    yield
    await db_disconnect()


settings = get_settings()

_fastapi_app = FastAPI(
    title="Latzu Entity API",
    description="Dynamic entity schema management and CRUD via Neo4j — GraphQL interface",
    version="2.0.0",
    lifespan=lifespan,
)

_fastapi_app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

graphql_app = GraphQLRouter(schema, context_getter=get_context)
_fastapi_app.include_router(graphql_app, prefix="/graphql")
_fastapi_app.include_router(auth_router)
_fastapi_app.include_router(whatsapp_router)


@_fastapi_app.get("/health", tags=["health"])
async def health():
    return {"status": "ok", "service": "entity-api", "graphql": "/graphql"}


# ─── Socket.IO server ──────────────────────────────────────────────────────────

sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins=settings.cors_origins_list or "*",
    logger=False,
    engineio_logger=False,
)


@sio.event
async def connect(sid, environ, auth):
    user_id = (auth or {}).get("userId", "anonymous")
    logger.info("WebSocket connected: sid=%s user=%s", sid, user_id)
    await sio.save_session(sid, {"user_id": user_id})


@sio.event
async def disconnect(sid):
    session = await sio.get_session(sid)
    logger.info("WebSocket disconnected: sid=%s user=%s", sid, session.get("user_id", "?"))


@sio.event
async def user_interaction(sid, data):
    """Receive client-emitted interaction events (analytics / future use)."""
    session = await sio.get_session(sid)
    logger.debug(
        "Interaction from user=%s type=%s",
        session.get("user_id"),
        (data or {}).get("interactionType"),
    )


# Wrap FastAPI with Socket.IO — socket.io requests hit this first, everything
# else falls through to FastAPI unchanged.
app = socketio.ASGIApp(sio, other_asgi_app=_fastapi_app)
