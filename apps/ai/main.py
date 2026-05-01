from contextlib import asynccontextmanager

import strawberry
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from strawberry.fastapi import GraphQLRouter
from strawberry.subscriptions import GRAPHQL_TRANSPORT_WS_PROTOCOL, GRAPHQL_WS_PROTOCOL

from apps.ai.graphql.mutations import Mutation
from apps.ai.graphql.queries import Query
from apps.ai.graphql.subscriptions import Subscription
from apps.ai.routers.learning import router as learning_router
from apps.ai.services.embeddings import ensure_vector_index
from apps.ai.services.learning.graph import ensure_learning_constraints
from core.auth import get_context
from core.config import get_settings
from core.db import connect, disconnect, ensure_constraints
from core.logging import setup_logging

schema = strawberry.Schema(query=Query, mutation=Mutation, subscription=Subscription)


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    await connect()
    await ensure_constraints()
    await ensure_vector_index()
    await ensure_learning_constraints()
    yield
    await disconnect()


settings = get_settings()

app = FastAPI(
    title="Latzu AI Service",
    description="AI capabilities: chat with RAG, knowledge extraction, YouTube processing — GraphQL interface",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

graphql_app = GraphQLRouter(
    schema,
    subscription_protocols=[GRAPHQL_TRANSPORT_WS_PROTOCOL, GRAPHQL_WS_PROTOCOL],
    context_getter=get_context,
)
app.include_router(graphql_app, prefix="/graphql")
app.include_router(learning_router)


@app.get("/health", tags=["health"])
async def health():
    return {"status": "ok", "service": "ai-service", "graphql": "/graphql"}
