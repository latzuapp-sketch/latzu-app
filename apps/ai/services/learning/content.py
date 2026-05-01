"""Just-in-time content generation for LUnit nodes in the adaptive learning system.

Generated content is stored as JSON in LUnit.generated_content.
Reuses the same generators as the study plan system (quiz, lesson, practice).
"""
import json
import logging
from datetime import UTC, datetime

from core.db import run_query, run_write

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def unit_has_content(unit_id: str) -> bool:
    rows = await run_query(
        "MATCH (u:LUnit {id: $id}) RETURN u.generated_content AS gc LIMIT 1",
        {"id": unit_id},
    )
    return bool(rows and rows[0].get("gc"))


async def get_unit_content(unit_id: str) -> dict | None:
    rows = await run_query(
        "MATCH (u:LUnit {id: $id}) RETURN u.generated_content AS gc, u.type AS type",
        {"id": unit_id},
    )
    if not rows or not rows[0].get("gc"):
        return None
    try:
        content = json.loads(rows[0]["gc"]) if isinstance(rows[0]["gc"], str) else rows[0]["gc"]
    except Exception:
        content = {}
    return {"unit_id": unit_id, "content_type": rows[0].get("type", ""), "content": content}


async def generate_content_for_unit(
    unit_id: str,
    adaptation_notes: str | None = None,
    force: bool = False,
) -> dict:
    """Generate and persist content for an LUnit. Idempotent unless force=True."""
    if not force and await unit_has_content(unit_id):
        logger.info("Unit %s already has content — skipping", unit_id)
        return {"unit_id": unit_id, "generated": False, "cached": True}

    rows = await run_query(
        """
        MATCH (u:LUnit {id: $id})
        OPTIONAL MATCH (c:LConcept)-[:HAS_UNIT]->(u)
        OPTIONAL MATCH (s:LSkill)-[:HAS_CONCEPT]->(c)
        RETURN u.title AS title, u.type AS type,
               coalesce(c.name, '') AS concept_name,
               coalesce(s.name, '') AS skill_name
        """,
        {"id": unit_id},
    )
    if not rows:
        return {"error": f"Unit {unit_id} not found", "generated": False}

    r = rows[0]
    title = r.get("title", "")
    unit_type = r.get("type", "lesson")
    plan_context = f"Skill: {r['skill_name']}. Concept: {r['concept_name']}." if r["skill_name"] else r["concept_name"]

    from apps.ai.services.study_content import (
        _generate_lesson,
        _generate_practice,
        _generate_quiz,
    )

    logger.info("Generating %s content for unit %s: %r", unit_type, unit_id, title)
    try:
        notes = adaptation_notes or ""
        if unit_type == "quiz":
            content_data = await _generate_quiz(title, plan_context, notes)
        elif unit_type == "practice":
            content_data = await _generate_practice(title, plan_context, notes)
        else:
            content_data = await _generate_lesson(title, plan_context, notes)

        await run_write(
            """
            MATCH (u:LUnit {id: $id})
            SET u.generated_content = $content, u.content_generated_at = $now
            """,
            {"id": unit_id, "content": json.dumps(content_data), "now": _now()},
        )
        logger.info("Content saved for unit %s (%s)", unit_id, unit_type)
        return {"unit_id": unit_id, "content_type": unit_type, "generated": True}

    except Exception as exc:
        logger.error("Content generation failed for unit %s: %s", unit_id, exc)
        return {"error": str(exc), "generated": False}


async def pregen_next_units(
    user_id: str,
    completed_unit_id: str,
    plan: dict,
    count: int = 3,
) -> None:
    """Background: pre-generate content for the next `count` eligible units."""
    from apps.ai.services.learning.graph import check_prereqs_met, get_candidate_units

    try:
        candidates = await get_candidate_units(user_id, plan)
        candidates = [c for c in candidates if c["unit"]["id"] != completed_unit_id]

        prereq_cache: dict[str, bool] = {}
        to_generate: list[str] = []
        for c in candidates:
            if len(to_generate) >= count:
                break
            concept_id = c["unit"].get("concept_id")
            if concept_id not in prereq_cache:
                prereq_cache[concept_id] = await check_prereqs_met(user_id, concept_id)
            if prereq_cache[concept_id] and not await unit_has_content(c["unit"]["id"]):
                to_generate.append(c["unit"]["id"])

        if not to_generate:
            return

        import asyncio as _asyncio
        await _asyncio.gather(*[generate_content_for_unit(uid) for uid in to_generate])
        logger.info("Pre-generated content for %d units after completing %s", len(to_generate), completed_unit_id)

    except Exception as exc:
        logger.warning("pregen_next_units failed: %s", exc)
