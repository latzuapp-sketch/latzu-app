"""Knowledge extraction service — text → structured Knowledge Graph in Neo4j.

Three strategies:
  narrative   → Events, Characters, Timeline (for stories / conversations)
  informative → Concepts, Principles, Hierarchy (for manuals / guides)
  universal   → Subject-Predicate-Object triples (generic fallback)
"""

import logging
import uuid
from typing import Any

from apps.ai.models.extraction import (
    ContentType,
    ExtractionRequest,
    ExtractionResponse,
    ExtractionResult,
    KnowledgeNode,
    KnowledgeRelationship,
)
from apps.ai.services.embeddings import store_embedding
from apps.ai.services.llm import generate_json
from core.db import run_write

logger = logging.getLogger(__name__)

# ─── Prompts ──────────────────────────────────────────────────────────────────

_CLASSIFY_PROMPT = """Classify the following text into exactly ONE category:
- "narrative": a story, dialogue, sequence of events, or fiction
- "informative": a manual, guide, tutorial, explanation, or reference material
- "universal": anything else (news, mixed, unclear)

Respond with ONLY a JSON object: {{"type": "<narrative|informative|universal>"}}

Text:
{text}"""

_NARRATIVE_PROMPT = """Extract a knowledge graph from this narrative text.
Return a JSON object with:
- "nodes": list of {{id (short slug), name, type (Character|Event|Place|Object|Concept), content (1-2 sentences)}}
- "relationships": list of {{source_id, target_id, type (PARTICIPATES_IN|LOCATED_AT|CAUSED|FOLLOWED_BY|etc), properties: {{}}}}
- "summary": one paragraph overview

Keep IDs short and slug-like (e.g. "john_doe", "battle_of_ice").
Extract 5-20 nodes and all meaningful relationships.

Text:
{text}"""

_INFORMATIVE_PROMPT = """Extract a knowledge graph from this informative/instructional text.
Return a JSON object with:
- "nodes": list of {{id (short slug), name, type (Concept|Principle|Step|Component|Term|Category), content (1-2 sentences)}}
- "relationships": list of {{source_id, target_id, type (REQUIRES|CONTAINS|EXPLAINS|LEADS_TO|IS_A|PART_OF|etc), properties: {{}}}}
- "summary": one paragraph overview

Keep IDs short and slug-like. Extract 5-20 nodes and all meaningful relationships.

Text:
{text}"""

_UNIVERSAL_PROMPT = """Extract Subject-Predicate-Object triples from this text to build a knowledge graph.
Return a JSON object with:
- "nodes": list of {{id (short slug), name, type (Entity|Concept|Person|Place|Event|Object), content (brief description)}}
- "relationships": list of {{source_id, target_id, type (PREDICATE in SCREAMING_SNAKE_CASE), properties: {{}}}}
- "summary": one paragraph overview

Extract the most important triples. Aim for 5-15 nodes.

Text:
{text}"""


# ─── Classification ───────────────────────────────────────────────────────────

async def classify_content(text: str) -> ContentType:
    preview = text[:2000]
    try:
        result = await generate_json(_CLASSIFY_PROMPT.format(text=preview), temperature=0.1)
        raw_type = result.get("type", "universal").lower()
        return ContentType(raw_type)
    except Exception as exc:
        logger.warning("Classification failed, using universal: %s", exc)
        return ContentType.UNIVERSAL


# ─── Strategy extractors ──────────────────────────────────────────────────────

async def _run_extraction_prompt(prompt_template: str, text: str) -> dict:
    return await generate_json(prompt_template.format(text=text), temperature=0.3)


def _parse_result(raw: dict, content_type: ContentType, source_ref: str) -> ExtractionResult:
    nodes = []
    for n in raw.get("nodes", []):
        nodes.append(KnowledgeNode(
            id=n.get("id") or str(uuid.uuid4())[:8],
            name=n.get("name", "Unknown"),
            type=n.get("type", "Entity"),
            content=n.get("content", ""),
            properties=n.get("properties", {}),
        ))

    relationships = []
    node_ids = {n.id for n in nodes}
    for r in raw.get("relationships", []):
        src = r.get("source_id", "")
        tgt = r.get("target_id", "")
        if src in node_ids and tgt in node_ids:
            relationships.append(KnowledgeRelationship(
                source_id=src,
                target_id=tgt,
                type=r.get("type", "RELATED_TO").upper().replace(" ", "_"),
                properties=r.get("properties", {}),
            ))

    return ExtractionResult(
        content_type=content_type,
        nodes=nodes,
        relationships=relationships,
        summary=raw.get("summary", ""),
        source_ref=source_ref,
    )


async def extract(request: ExtractionRequest) -> ExtractionResult:
    content_type = request.hint or await classify_content(request.text)

    prompt_map = {
        ContentType.NARRATIVE: _NARRATIVE_PROMPT,
        ContentType.INFORMATIVE: _INFORMATIVE_PROMPT,
        ContentType.UNIVERSAL: _UNIVERSAL_PROMPT,
    }

    raw = await _run_extraction_prompt(prompt_map[content_type], request.text)
    return _parse_result(raw, content_type, request.source_ref)


# ─── Neo4j persistence ────────────────────────────────────────────────────────

async def save_extraction(
    result: ExtractionResult,
    user_id: str | None = None,
    visibility: str = "private",
) -> ExtractionResponse:
    """Persist extracted nodes and relationships to Neo4j.

    user_id: owner of these nodes — if provided, nodes are private to that user
             and linked via (:User)-[:OWNS]->(:KnowledgeNode).
    visibility: "private" (only owner) | "public" (visible to all users in RAG).
    """
    import json as _json

    nodes_created = 0
    rels_created = 0

    for node in result.nodes:
        await run_write(
            "MERGE (n:KnowledgeNode {id: $id}) "
            "SET n.name = $name, n.type = $type, n.content = $content, "
            "n.source_ref = $source_ref, n.properties = $properties, "
            "n.user_id = $user_id, n.visibility = $visibility",
            {
                "id": node.id,
                "name": node.name,
                "type": node.type,
                "content": node.content,
                "source_ref": result.source_ref,
                "properties": _json.dumps(node.properties),
                "user_id": user_id,
                "visibility": visibility,
            },
        )
        nodes_created += 1

        # Link node to its owner
        if user_id:
            await run_write(
                "MATCH (u:User {id: $uid}), (n:KnowledgeNode {id: $nid}) "
                "MERGE (u)-[:OWNS]->(n)",
                {"uid": user_id, "nid": node.id},
            )

        # Generate embedding (non-blocking on failure)
        embed_text = f"{node.name}: {node.content}"
        try:
            await store_embedding(node.id, embed_text)
        except Exception as exc:
            logger.warning("Embedding skipped for node %s: %s", node.id, exc)

    for rel in result.relationships:
        await run_write(
            f"MATCH (a:KnowledgeNode {{id: $src}}), (b:KnowledgeNode {{id: $tgt}}) "
            f"MERGE (a)-[r:{rel.type}]->(b)",
            {"src": rel.source_id, "tgt": rel.target_id},
        )
        rels_created += 1

    logger.info(
        "Saved extraction: %d nodes, %d rels, type=%s, user=%s",
        nodes_created, rels_created, result.content_type, user_id or "global",
    )

    return ExtractionResponse(
        content_type=result.content_type,
        nodes_created=nodes_created,
        relationships_created=rels_created,
        summary=result.summary,
        source_ref=result.source_ref,
    )


async def extract_and_save(
    request: ExtractionRequest,
    user_id: str | None = None,
    visibility: str = "private",
) -> ExtractionResponse:
    result = await extract(request)
    return await save_extraction(result, user_id=user_id, visibility=visibility)
