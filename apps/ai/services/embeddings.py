"""Embedding service — generate vectors and search Neo4j vector index."""

import asyncio
import logging
from typing import Any

from core.config import get_settings
from core.db import run_query, run_write

logger = logging.getLogger(__name__)

VECTOR_INDEX_NAME = "knowledge_embeddings"

# ─── Gemini embedding (lazy singleton) ───────────────────────────────────────

_genai_client = None


def _get_genai_client():
    global _genai_client
    if _genai_client is None:
        from google import genai
        settings = get_settings()
        _genai_client = genai.Client(api_key=settings.gemini_api_key)
    return _genai_client


async def _embed_text_gemini(text: str) -> list[float]:
    from google import genai
    settings = get_settings()
    client = _get_genai_client()
    response = await client.aio.models.embed_content(
        model=settings.embedding_model,
        contents=text,
        config=genai.types.EmbedContentConfig(
            output_dimensionality=settings.embedding_dimension,
        ),
    )
    return list(response.embeddings[0].values)


# ─── Provider-dispatched embed_text ──────────────────────────────────────────

async def embed_text(text: str) -> list[float]:
    """Generate an embedding vector using the configured AI provider.

    Note: switching AI_PROVIDER after embeddings have been stored requires
    re-indexing all KnowledgeNodes, as vectors from different models are
    not compatible with each other.
    """
    settings = get_settings()
    if settings.ai_provider == "azure_openai":
        from apps.ai.services.azure_openai import embed_text as _azure_embed
        return await _azure_embed(text)
    return await _embed_text_gemini(text)


async def ensure_vector_index() -> None:
    """Create the Neo4j vector index if it does not exist."""
    settings = get_settings()
    try:
        await run_write(
            f"CREATE VECTOR INDEX {VECTOR_INDEX_NAME} IF NOT EXISTS "
            "FOR (n:KnowledgeNode) ON (n.embedding) "
            f"OPTIONS {{indexConfig: {{`vector.dimensions`: {settings.embedding_dimension}, "
            f"`vector.similarity_function`: 'cosine'}}}}"
        )
        logger.info("Vector index '%s' ensured.", VECTOR_INDEX_NAME)
    except Exception as exc:
        logger.warning("Could not create vector index: %s", exc)


async def store_embedding(node_id: str, text: str) -> None:
    """Compute and store an embedding on a KnowledgeNode."""
    vector = await embed_text(text)
    await run_write(
        "MATCH (n:KnowledgeNode {id: $id}) SET n.embedding = $embedding, n.embedding_text = $text",
        {"id": node_id, "embedding": vector, "text": text},
    )


async def vector_search(
    query: str,
    top_k: int = 5,
    min_score: float = 0.7,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """Search the knowledge graph for nodes semantically similar to query.

    If user_id is provided, results include:
      - The user's own private nodes (any score)
      - Public / legacy nodes (no user_id set)
    Without user_id, returns all nodes (backward-compatible for admin/global use).
    """
    query_vector = await embed_text(query)

    if user_id:
        # User-scoped: own private nodes + global public nodes
        # Fetch more candidates so filtering leaves enough results
        fetch_k = max(top_k * 4, 20)
        rows = await run_query(
            f"CALL db.index.vector.queryNodes('{VECTOR_INDEX_NAME}', $top_k, $embedding) "
            "YIELD node, score "
            "WHERE score >= $min_score "
            "  AND (node.user_id = $uid OR node.user_id IS NULL OR node.visibility = 'public') "
            "RETURN node.id AS id, node.name AS name, node.type AS type, "
            "       node.content AS content, node.user_id AS user_id, score "
            "ORDER BY score DESC "
            f"LIMIT {top_k}",
            {"top_k": fetch_k, "embedding": query_vector, "min_score": min_score, "uid": user_id},
        )
    else:
        rows = await run_query(
            f"CALL db.index.vector.queryNodes('{VECTOR_INDEX_NAME}', $top_k, $embedding) "
            "YIELD node, score "
            "WHERE score >= $min_score "
            "RETURN node.id AS id, node.name AS name, node.type AS type, "
            "node.content AS content, score "
            "ORDER BY score DESC",
            {"top_k": top_k, "embedding": query_vector, "min_score": min_score},
        )
    return rows
