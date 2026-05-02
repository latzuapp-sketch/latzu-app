"""Latzu Unified API — entity management + AI capabilities on a single service."""

import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import socketio
import strawberry
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from strawberry.fastapi import GraphQLRouter
from strawberry.subscriptions import GRAPHQL_TRANSPORT_WS_PROTOCOL, GRAPHQL_WS_PROTOCOL

from apps.api.graphql.mutations import Mutation as EntityMutation
from apps.api.graphql.queries import Query as EntityQuery
from apps.ai.routers.cron import router as cron_router
from apps.ai.routers.files import router as files_router
from apps.ai.routers.tts import router as tts_router
from apps.api.routers.auth import router as auth_router
from apps.api.routers.billing import router as billing_router
from apps.ai.graphql.mutations import Mutation as AIMutation
from apps.ai.graphql.queries import Query as AIQuery
from apps.ai.graphql.subscriptions import Subscription
from apps.ai.services.embeddings import ensure_vector_index
from core.auth import get_context
from core.config import get_settings
from core.db import connect as db_connect, disconnect as db_disconnect, ensure_constraints, run_query, run_write
from core.logging import setup_logging
from apps.ai.services.tracing import setup_tracing

logger = logging.getLogger(__name__)

# ── Merged GraphQL schema ──────────────────────────────────────────────────────


@strawberry.type
class Query(EntityQuery, AIQuery):
    pass


@strawberry.type
class Mutation(EntityMutation, AIMutation):
    pass


schema = strawberry.Schema(query=Query, mutation=Mutation, subscription=Subscription)

# ── Entity type seeds ──────────────────────────────────────────────────────────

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
    {
        "name": "Project",
        "description": "Trello-style project that groups boards, tasks, and members",
        "properties": [
            {"name": "name",           "type": "string", "required": True,  "description": "Project name"},
            {"name": "key",            "type": "string", "required": False, "description": "Short key, e.g. WORK"},
            {"name": "description",    "type": "string", "required": False, "description": "Project description"},
            {"name": "ownerUserId",    "type": "string", "required": True,  "description": "Owner user ID"},
            {"name": "ownerName",      "type": "string", "required": False, "description": "Owner display name"},
            {"name": "tenantId",       "type": "string", "required": False, "description": "Tenant scope"},
            {"name": "memberUserIds",  "type": "array",  "required": False, "description": "Member user IDs"},
            {"name": "memberNames",    "type": "array",  "required": False, "description": "Member display names"},
            {"name": "members",        "type": "array",  "required": False, "description": "Full member objects"},
            {"name": "userId",         "type": "string", "required": True,  "description": "Owner user ID (legacy alias)"},
        ],
    },
    {
        "name": "Board",
        "description": "Kanban-style board within a Project",
        "properties": [
            {"name": "projectId",      "type": "string", "required": True,  "description": "Parent Project ID"},
            {"name": "name",           "type": "string", "required": True,  "description": "Board name"},
            {"name": "description",    "type": "string", "required": False, "description": "Board description"},
            {"name": "ownerUserId",    "type": "string", "required": True,  "description": "Owner user ID"},
            {"name": "memberUserIds",  "type": "array",  "required": False, "description": "Member user IDs"},
            {"name": "memberNames",    "type": "array",  "required": False, "description": "Member display names"},
            {"name": "userId",         "type": "string", "required": True,  "description": "Owner user ID (legacy alias)"},
        ],
    },
    {
        "name": "BoardList",
        "description": "Column within a Board (todo / in_progress / done / custom)",
        "properties": [
            {"name": "projectId",        "type": "string", "required": True,  "description": "Parent Project ID"},
            {"name": "boardId",          "type": "string", "required": True,  "description": "Parent Board ID"},
            {"name": "name",             "type": "string", "required": True,  "description": "List name"},
            {"name": "description",      "type": "string", "required": False, "description": "List description"},
            {"name": "order",            "type": "number", "required": False, "description": "Display order"},
            {"name": "kind",             "type": "string", "required": False, "description": "todo | in_progress | done | custom"},
            {"name": "mapsToTaskStatus", "type": "string", "required": False, "description": "Task status this list represents"},
            {"name": "userId",           "type": "string", "required": True,  "description": "Owner user ID"},
        ],
    },
    {
        "name": "TaskComment",
        "description": "Comment attached to a PlanningTask",
        "properties": [
            {"name": "taskId",       "type": "string", "required": True,  "description": "Target task ID"},
            {"name": "projectId",    "type": "string", "required": False, "description": "Parent Project ID"},
            {"name": "boardId",      "type": "string", "required": False, "description": "Parent Board ID"},
            {"name": "authorUserId", "type": "string", "required": True,  "description": "Author user ID"},
            {"name": "authorName",   "type": "string", "required": False, "description": "Author display name"},
            {"name": "body",         "type": "string", "required": True,  "description": "Comment body"},
            {"name": "userId",       "type": "string", "required": True,  "description": "Owner user ID"},
        ],
    },
    {
        "name": "ActivityEvent",
        "description": "Audit log entry for task / board / project actions",
        "properties": [
            {"name": "taskId",      "type": "string", "required": False, "description": "Related task ID"},
            {"name": "projectId",   "type": "string", "required": False, "description": "Related project ID"},
            {"name": "boardId",     "type": "string", "required": False, "description": "Related board ID"},
            {"name": "actorUserId", "type": "string", "required": True,  "description": "User who performed the action"},
            {"name": "actorName",   "type": "string", "required": False, "description": "Actor display name"},
            {"name": "action",      "type": "string", "required": True,  "description": "Action verb (created | updated | moved | ...)"},
            {"name": "summary",     "type": "string", "required": False, "description": "Human-readable summary"},
            {"name": "payload",     "type": "object", "required": False, "description": "Action-specific payload"},
            {"name": "userId",      "type": "string", "required": True,  "description": "Owner user ID"},
        ],
    },
]


async def seed_entity_types() -> None:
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


# ── Lifespan ───────────────────────────────────────────────────────────────────


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    setup_tracing()
    await db_connect()
    await ensure_constraints()
    await ensure_vector_index()
    await seed_entity_types()
    from apps.ai.services.notification_poller import start_notification_poller
    await start_notification_poller(sio)
    yield
    from apps.ai.services.notification_poller import stop_notification_poller
    await stop_notification_poller()
    await db_disconnect()


# ── FastAPI app ────────────────────────────────────────────────────────────────

settings = get_settings()

_fastapi_app = FastAPI(
    title="Latzu API",
    description="Unified API: entity management + AI capabilities — GraphQL interface",
    version="3.0.0",
    lifespan=lifespan,
)

_fastapi_app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_ALLOWED_ORIGINS: set[str] = set(settings.cors_origins_list)


@_fastapi_app.middleware("http")
async def enforce_origin(request: Request, call_next):
    # Health checks and server-to-server calls (no Origin header) pass through
    origin = request.headers.get("origin")
    if origin and origin not in _ALLOWED_ORIGINS:
        return JSONResponse({"detail": "Origin not allowed"}, status_code=403)
    return await call_next(request)


graphql_app = GraphQLRouter(
    schema,
    subscription_protocols=[GRAPHQL_TRANSPORT_WS_PROTOCOL, GRAPHQL_WS_PROTOCOL],
    context_getter=get_context,
)
_fastapi_app.include_router(graphql_app, prefix="/graphql")
_fastapi_app.include_router(auth_router)
_fastapi_app.include_router(billing_router)
_fastapi_app.include_router(tts_router)
_fastapi_app.include_router(files_router, prefix="/api")
_fastapi_app.include_router(cron_router)


@_fastapi_app.get("/health", tags=["health"])
async def health():
    return {"status": "ok", "service": "latzu-api", "graphql": "/graphql"}


# ── Socket.IO ──────────────────────────────────────────────────────────────────

sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins=settings.cors_origins_list or "*",
    logger=False,
    engineio_logger=False,
)

# Make the Socket.IO server reachable from the cron router (which lives in
# the FastAPI sub-app and otherwise has no handle on it).
_fastapi_app.state.sio = sio


@sio.event
async def connect(sid, environ, auth):
    user_id = (auth or {}).get("userId", "anonymous")
    logger.info("WebSocket connected: sid=%s user=%s", sid, user_id)
    await sio.save_session(sid, {"user_id": user_id})
    if user_id and user_id != "anonymous":
        await sio.enter_room(sid, f"user_{user_id}")


@sio.event
async def disconnect(sid):
    session = await sio.get_session(sid)
    logger.info("WebSocket disconnected: sid=%s user=%s", sid, session.get("user_id", "?"))


@sio.event
async def user_interaction(sid, data):
    session = await sio.get_session(sid)
    logger.debug(
        "Interaction from user=%s type=%s",
        session.get("user_id"),
        (data or {}).get("interactionType"),
    )


app = socketio.ASGIApp(sio, other_asgi_app=_fastapi_app)
