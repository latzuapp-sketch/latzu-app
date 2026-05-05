"""Node classifier — adds AI-generated category/domain/difficulty/tags to KnowledgeNodes.

Runs in batches (5–10 nodes per LLM call) to keep cost bounded. Versioned via
`auto_tags_version`: bumping CLASSIFIER_VERSION forces a full re-classification
on the next cron tick.

Stored fields on (:KnowledgeNode):
  - auto_category       short top-level bucket ("matemáticas", "hábitos", ...)
  - auto_domain         broader area ("ciencia", "vida personal", "negocio", ...)
  - auto_difficulty     "intro" | "intermediate" | "advanced"
  - auto_tags           JSON-encoded list[str] of fine-grained themes
  - auto_tags_version   int — equals CLASSIFIER_VERSION when up to date
  - auto_tags_updated_at  iso timestamp

Exposed at the GraphQL layer as autoCategory / autoDomain / autoDifficulty /
autoTags so the frontend can render YouTube-style filter chips on every row.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from apps.ai.services.llm import generate_json
from core.db import run_query, run_write

logger = logging.getLogger(__name__)


# Bump when the prompt or schema changes — every node will be re-classified.
CLASSIFIER_VERSION = 1

# Tunables
_BATCH_SIZE = 8       # nodes per single LLM call (kept small to fit context)
_PARALLEL = 3         # parallel LLM calls


_PROMPT = """You are a knowledge-graph classifier. For each numbered item below,
return a category, domain, difficulty level and 2–5 short thematic tags.

Output a JSON object with key "items" — a list of objects in the SAME ORDER as the
input, each with these fields:
  - "id": the item id (echo it back)
  - "category": short noun phrase, lowercase, in Spanish
                (the top-level bucket — e.g. "hábitos", "álgebra lineal",
                 "fisiología", "marketing digital"). Reuse existing buckets when
                 possible — do not invent a near-duplicate.
  - "domain": broader area, one of:
              "ciencia", "matemática", "tecnología", "salud", "negocio",
              "finanzas", "arte", "historia", "filosofía", "psicología",
              "vida personal", "deportes", "idiomas", "otro"
  - "difficulty": "intro" | "intermediate" | "advanced"
  - "tags": list of 2–5 lowercase short Spanish tags, no spaces if possible
            (use hyphens), e.g. ["hábitos-atómicos", "rutina"]

Be concise. Same item must always get the same category — be deterministic.

ITEMS:
{items}
"""


# ─── Public API ──────────────────────────────────────────────────────────────

async def classify_pending(
    user_id: str | None = None,
    limit: int = 60,
) -> dict[str, Any]:
    """Find unclassified or stale-version nodes and classify them.

    user_id: when set, scope to that user's nodes (private + public). When None,
             scans all nodes (used by global cron tick).
    limit:   max nodes to process per call (cron tick budget).

    Returns a summary dict.
    """
    started_at = _now_iso()
    nodes = await _fetch_pending_nodes(user_id=user_id, limit=limit)
    if not nodes:
        return {
            "started_at": started_at,
            "processed": 0,
            "classified": 0,
            "errors": 0,
        }

    batches = [nodes[i:i + _BATCH_SIZE] for i in range(0, len(nodes), _BATCH_SIZE)]
    sem = asyncio.Semaphore(_PARALLEL)

    async def _run(batch: list[dict[str, Any]]) -> tuple[int, int]:
        async with sem:
            return await _classify_and_persist(batch)

    results = await asyncio.gather(*(_run(b) for b in batches), return_exceptions=True)
    classified = 0
    errors = 0
    for r in results:
        if isinstance(r, BaseException):
            logger.warning("Classifier batch failed: %s", r)
            errors += 1
            continue
        ok, fail = r
        classified += ok
        errors += fail

    summary = {
        "started_at": started_at,
        "finished_at": _now_iso(),
        "processed": len(nodes),
        "classified": classified,
        "errors": errors,
        "batches": len(batches),
        "version": CLASSIFIER_VERSION,
    }
    logger.info(
        "Node classifier: processed=%d classified=%d errors=%d (v%d)",
        len(nodes), classified, errors, CLASSIFIER_VERSION,
    )
    return summary


async def classify_node(node_id: str) -> bool:
    """Classify a single node by id. Returns True on success.

    Useful for synchronous classification right after extraction (optional —
    the cron will pick it up otherwise).
    """
    rows = await run_query(
        """
        MATCH (n:KnowledgeNode {id: $id})
        RETURN n.id AS id, n.name AS name, n.type AS type, n.content AS content
        """,
        {"id": node_id},
    )
    if not rows:
        return False
    ok, _ = await _classify_and_persist([_row_to_input(rows[0])])
    return ok > 0


# ─── Internal helpers ────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _row_to_input(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id") or "",
        "name": row.get("name") or "",
        "type": row.get("type") or "",
        "content": (row.get("content") or "")[:600],
    }


async def _fetch_pending_nodes(
    user_id: str | None,
    limit: int,
) -> list[dict[str, Any]]:
    """Return nodes that need classification.

    Skips curated 'book' rows because they already carry hand-curated tags from
    the enrichment pipeline.
    """
    where_user = "AND (n.user_id = $uid OR n.user_id IS NULL)" if user_id else ""
    cypher = f"""
        MATCH (n:KnowledgeNode)
        WHERE coalesce(n.auto_tags_version, 0) < $version
          AND coalesce(n.type, '') <> 'book'
          {where_user}
        RETURN n.id AS id, n.name AS name, n.type AS type, n.content AS content
        ORDER BY coalesce(n.auto_tags_version, 0) ASC, n.id ASC
        LIMIT $limit
    """
    params: dict[str, Any] = {"version": CLASSIFIER_VERSION, "limit": limit}
    if user_id:
        params["uid"] = user_id
    rows = await run_query(cypher, params)
    return [_row_to_input(r) for r in rows]


def _format_items(batch: list[dict[str, Any]]) -> str:
    """Render the batch into a numbered, compact prompt block."""
    parts = []
    for i, item in enumerate(batch, start=1):
        parts.append(
            f"{i}. id={item['id']!r} type={item['type']!r}\n"
            f"   name: {item['name']}\n"
            f"   content: {item['content']}"
        )
    return "\n\n".join(parts)


async def _classify_and_persist(batch: list[dict[str, Any]]) -> tuple[int, int]:
    """Run one LLM call for a batch, persist results. Returns (ok_count, fail_count)."""
    if not batch:
        return 0, 0

    prompt = _PROMPT.format(items=_format_items(batch))
    try:
        raw = await generate_json(prompt, temperature=0.1)
    except Exception as exc:
        logger.warning("Classifier LLM call failed: %s", exc)
        return 0, len(batch)

    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        logger.warning("Classifier returned no items array; raw=%r", raw)
        return 0, len(batch)

    by_id = {it["id"]: it for it in batch}
    now = _now_iso()
    ok = 0
    fail = 0

    for entry in items:
        if not isinstance(entry, dict):
            fail += 1
            continue
        node_id = str(entry.get("id") or "").strip()
        if not node_id or node_id not in by_id:
            fail += 1
            continue
        try:
            await _persist_classification(
                node_id=node_id,
                category=str(entry.get("category") or "").strip().lower(),
                domain=str(entry.get("domain") or "").strip().lower(),
                difficulty=str(entry.get("difficulty") or "").strip().lower(),
                tags=_normalize_tags(entry.get("tags")),
                updated_at=now,
            )
            ok += 1
        except Exception as exc:
            logger.warning("Persist classification failed for %s: %s", node_id, exc)
            fail += 1

    # Bump version even on rows the LLM skipped, so we don't retry forever.
    missing_ids = [
        nid for nid in by_id
        if nid not in {str((e or {}).get("id", "")).strip() for e in items if isinstance(e, dict)}
    ]
    if missing_ids:
        await _bump_version_only(missing_ids, updated_at=now)

    return ok, fail


def _normalize_tags(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for t in raw:
        if not isinstance(t, str):
            continue
        s = t.strip().lower().replace(" ", "-")
        if s and s not in out:
            out.append(s)
        if len(out) >= 5:
            break
    return out


async def _persist_classification(
    *,
    node_id: str,
    category: str,
    domain: str,
    difficulty: str,
    tags: list[str],
    updated_at: str,
) -> None:
    await run_write(
        """
        MATCH (n:KnowledgeNode {id: $id})
        SET n.auto_category = $category,
            n.auto_domain = $domain,
            n.auto_difficulty = $difficulty,
            n.auto_tags = $tags,
            n.auto_tags_version = $version,
            n.auto_tags_updated_at = $now
        """,
        {
            "id": node_id,
            "category": category or None,
            "domain": domain or None,
            "difficulty": difficulty or None,
            "tags": json.dumps(tags, ensure_ascii=False),
            "version": CLASSIFIER_VERSION,
            "now": updated_at,
        },
    )


async def _bump_version_only(node_ids: list[str], updated_at: str) -> None:
    await run_write(
        """
        UNWIND $ids AS nid
        MATCH (n:KnowledgeNode {id: nid})
        SET n.auto_tags_version = $version,
            n.auto_tags_updated_at = $now
        """,
        {"ids": node_ids, "version": CLASSIFIER_VERSION, "now": updated_at},
    )
