"""Adaptive Learning Navigation REST endpoints.

POST /learning/onboarding        — Parse free text → create learning plan
GET  /learning/next-unit/{uid}   — Decision engine: best next unit to study
POST /learning/attempt           — Record attempt + run micro-loop (BKT + K score)
GET  /learning/plan/{uid}        — Progress overview and credit tracking
GET  /learning/profile/{uid}     — Mastery breakdown per concept
"""
import asyncio
import logging
from datetime import UTC, datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from apps.ai.services.learning.bkt import bkt_update, ebbinghaus, knowledge_score
from apps.ai.services.learning.content import get_unit_content, pregen_next_units
from apps.ai.services.learning.engine import compute_plan_credits, get_next_unit
from apps.ai.services.learning.graph import (
    get_concept_mastery_summary,
    get_plan,
    get_unit,
    get_user_mastery,
    propagate_concept_mastery,
    save_attempt,
    upsert_mastery,
)
from apps.ai.services.learning.onboarding import (
    create_learning_plan,
    generate_topic_suggestions,
    parse_onboarding_text,
)
from core.auth import CurrentUser, get_current_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/learning", tags=["learning"])


# ─── Onboarding ───────────────────────────────────────────────────────────────

class OnboardingRequest(BaseModel):
    text: str = Field(..., description="Free-text description of what the user wants to learn")


@router.post("/onboarding", summary="Create a personalised learning plan from free text")
async def onboarding(
    body: OnboardingRequest,
    user: CurrentUser = Depends(get_current_user),
):
    parsed = await parse_onboarding_text(body.text)
    return await create_learning_plan(user.user_id, parsed)


# ─── Topic suggestions ────────────────────────────────────────────────────────

class SuggestionsRequest(BaseModel):
    topic: str = Field(..., min_length=2, description="Topic the user wants to learn")
    experience_level: str = Field("beginner", description="beginner | intermediate | advanced")


@router.post("/suggestions", summary="Generate intelligent suggestions for a learning topic")
async def get_suggestions(body: SuggestionsRequest):
    return await generate_topic_suggestions(body.topic, body.experience_level)


# ─── Next unit ────────────────────────────────────────────────────────────────

@router.get("/next-unit/{user_id}", summary="Decision engine: best next unit to study")
async def next_unit(
    user_id: str,
    available_minutes: Optional[int] = Query(None, description="Minutes available for this session"),
    user: CurrentUser = Depends(get_current_user),
):
    result = await get_next_unit(user.user_id, available_minutes)
    if result is None:
        return {
            "unit": None,
            "message": (
                "No hay unidades disponibles. "
                "Verifica que completaste el onboarding o que no has dominado ya todas las unidades (K ≥ 0.85)."
            ),
        }
    # Include pre-generated content if available
    unit_id = result["unit"]["id"]
    content = await get_unit_content(unit_id)
    result["content"] = content
    return result


# ─── Attempt (micro-loop) ─────────────────────────────────────────────────────

class AttemptRequest(BaseModel):
    unit_id: str
    score: float = Field(..., ge=0.0, le=1.0, description="Raw score 0.0–1.0")
    outcome_type: str = Field("quiz", description="quiz | flashcard | reading | practice")
    duration_minutes: float = Field(0.0, ge=0.0)


@router.post("/attempt", summary="Record an attempt and run the micro adaptive loop")
async def record_attempt(
    body: AttemptRequest,
    user: CurrentUser = Depends(get_current_user),
):
    uid = user.user_id

    unit = await get_unit(body.unit_id)
    if not unit:
        return {"error": f"Unidad '{body.unit_id}' no encontrada"}

    concept_id: str | None = unit.get("concept_id")

    # Load current mastery
    mastery = await get_user_mastery(uid, body.unit_id)
    old_bkt = float(mastery.get("bkt_p", 0.0))
    old_C = float(mastery.get("C", 0.0))
    old_A = float(mastery.get("A", 0.0))
    old_stability = float(mastery.get("stability", 1.0))

    correct = body.score >= 0.5

    # BKT update
    new_bkt = bkt_update(old_bkt, correct)

    # Comprehension: recency-weighted rolling average
    new_C = round(0.3 * old_C + 0.7 * body.score, 4)

    # Application: only for practice / quiz types
    if body.outcome_type in ("practice", "quiz"):
        new_A = round(0.3 * old_A + 0.7 * body.score, 4)
    else:
        new_A = old_A

    # Stability increases on success, decreases on failure (drives Ebbinghaus schedule)
    new_stability = round(
        old_stability * 1.5 if correct else max(0.5, old_stability * 0.5),
        4,
    )

    # Retention is 1.0 right after a review (will decay via Ebbinghaus over time)
    new_R = 1.0 if correct else 0.6

    new_K = knowledge_score(new_C, new_R, new_A)
    now_iso = datetime.now(UTC).isoformat()

    await upsert_mastery(uid, body.unit_id, "unit", {
        "K": new_K, "C": new_C, "R": new_R, "A": new_A,
        "bkt_p": new_bkt, "stability": new_stability,
        "last_attempt_at": now_iso,
    })

    attempt_id = await save_attempt(
        uid, body.unit_id, body.score, body.outcome_type, body.duration_minutes,
        bkt_before=old_bkt, bkt_after=new_bkt,
    )

    # Propagate mastery to concept level + pre-generate next 3 units (background)
    plan = await get_plan(uid)
    if concept_id:
        asyncio.create_task(propagate_concept_mastery(uid, concept_id))
    if plan:
        asyncio.create_task(pregen_next_units(uid, body.unit_id, plan, count=3))

    return {
        "attempt_id": attempt_id,
        "unit_id": body.unit_id,
        "concept_id": concept_id,
        "score": body.score,
        "bkt_p_before": round(old_bkt, 4),
        "bkt_p_after": round(new_bkt, 4),
        "K": round(new_K, 4),
        "C": round(new_C, 4),
        "R": round(new_R, 4),
        "A": round(new_A, 4),
        "mastered": new_K >= 0.85,
    }


# ─── Plan progress ────────────────────────────────────────────────────────────

@router.get("/plan/{user_id}", summary="Credit tracking and overall plan progress")
async def get_plan_progress(
    user_id: str,
    user: CurrentUser = Depends(get_current_user),
):
    import json as _json

    plan = await get_plan(user.user_id)
    if not plan:
        return {
            "plan": None,
            "message": "No hay plan activo. Usa POST /learning/onboarding para empezar.",
        }

    concept_ids_raw = plan.get("concept_ids", "[]")
    try:
        concept_ids = _json.loads(concept_ids_raw) if isinstance(concept_ids_raw, str) else concept_ids_raw
    except Exception:
        concept_ids = []

    credits = await compute_plan_credits(concept_ids, user.user_id)
    total = float(plan.get("total_credits", 0))
    earned = credits["earned_credits"]
    remaining = max(0.0, total - earned)
    progress_pct = round(earned / total * 100 if total > 0 else 0, 1)

    return {
        "plan_id": plan.get("id"),
        "objective": plan.get("objective_name", ""),
        "total_credits": total,
        "earned_credits": round(earned, 2),
        "remaining_credits": round(remaining, 2),
        "daily_target": float(plan.get("daily_target", 0)),
        "hours_per_day": float(plan.get("hours_per_day", 1)),
        "days_available": int(plan.get("days_available", 30)),
        "progress_pct": progress_pct,
        "concept_count": len(concept_ids),
        "start_date": plan.get("start_date"),
        "end_date": plan.get("end_date"),
        "experience_level": plan.get("experience_level", "beginner"),
    }


# ─── User profile ─────────────────────────────────────────────────────────────

@router.get("/profile/{user_id}", summary="Mastery breakdown per concept with live Ebbinghaus retention")
async def get_profile(
    user_id: str,
    user: CurrentUser = Depends(get_current_user),
):
    concepts = await get_concept_mastery_summary(user.user_id)

    # Refresh retention values in-memory using Ebbinghaus (no DB write on read)
    for c in concepts:
        last = c.get("last_attempt_at")
        if last:
            stability = float(c.get("stability", 1.0) or 1.0)
            c["R_current"] = ebbinghaus(last, stability)
            c["K_current"] = round(knowledge_score(
                float(c.get("C") or 0),
                c["R_current"],
                float(c.get("A") or 0),
            ), 4)
        else:
            c["R_current"] = 0.0
            c["K_current"] = 0.0

    return {
        "user_id": user.user_id,
        "concepts": concepts,
        "total_concepts": len(concepts),
        "mastered_concepts": sum(1 for c in concepts if float(c.get("K_current", 0)) >= 0.85),
    }
