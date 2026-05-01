"""Decision engine: multi-criteria scoring to select the next best learning unit."""
from datetime import UTC, datetime

from apps.ai.services.learning.graph import (
    check_prereqs_met,
    get_candidate_units,
    get_plan,
)

# Unit types that count as "practice" for learning_style preference
_PRACTICE_TYPES = {"quiz", "practice"}
_READING_TYPES = {"lesson", "reading"}

# Urgency floor by motivation — exam/job students feel more time pressure
_MOTIVATION_URGENCY_FLOOR = {
    "exam": 0.5,
    "job": 0.35,
    "project": 0.25,
    "curiosity": 0.0,
}


def _score_unit(
    unit: dict,
    mastery: dict,
    plan: dict,
    available_minutes: int | None,
) -> tuple[float, dict]:
    K = float(mastery.get("K", 0.0))
    difficulty = float(unit.get("difficulty", 0.5))
    est_minutes = float(unit.get("est_minutes", 15))
    base_credits = float(unit.get("base_credits", 1))
    daily_target = float(plan.get("daily_target", 5))
    learning_style: str = plan.get("learning_style", "mixed") or "mixed"
    motivation: str = plan.get("motivation", "curiosity") or "curiosity"

    # ── Difficulty match — ZDP peaks when difficulty ≈ K + 0.2 ──────────────
    zdp_target = min(1.0, K + 0.2)
    diff_match = max(0.0, 1.0 - abs(difficulty - zdp_target) * 2.0)

    # ── Impact — credit weight relative to daily target ──────────────────────
    impact = min(1.0, base_credits / max(daily_target, 1))

    # ── Urgency — days since last attempt ────────────────────────────────────
    last_attempt = mastery.get("last_attempt_at")
    urgency_floor = _MOTIVATION_URGENCY_FLOOR.get(motivation, 0.0)
    if not last_attempt:
        urgency = max(0.8, urgency_floor)
    else:
        try:
            last = datetime.fromisoformat(last_attempt.replace("Z", "+00:00"))
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            days_since = (datetime.now(UTC) - last).days
            raw_urgency = min(1.0, days_since / 7.0)
            # Motivation floor ensures high-stakes learners always have some urgency
            urgency = max(raw_urgency, urgency_floor)
        except Exception:
            urgency = max(0.3, urgency_floor)

    # ── Fits time — unit duration vs available session time ──────────────────
    if available_minutes and available_minutes > 0:
        fits = (
            1.0
            if est_minutes <= available_minutes
            else max(0.0, 1.0 - (est_minutes - available_minutes) / est_minutes)
        )
    else:
        fits = 0.5

    # ── Type preference — match unit type to learning style ──────────────────
    unit_type: str = unit.get("type", "") or ""
    if learning_style == "practice":
        type_pref = 1.0 if unit_type in _PRACTICE_TYPES else 0.0
    elif learning_style == "reading":
        type_pref = 1.0 if unit_type in _READING_TYPES else 0.0
    else:
        type_pref = 0.5  # mixed → neutral

    # Weighted sum (weights sum to 1.0)
    score = (
        0.30 * diff_match
        + 0.22 * impact
        + 0.22 * urgency
        + 0.13 * fits
        + 0.13 * type_pref
    )
    return round(score, 4), {
        "difficulty_match": round(diff_match, 3),
        "impact": round(impact, 3),
        "urgency": round(urgency, 3),
        "fits_time": round(fits, 3),
        "type_preference": round(type_pref, 3),
    }


async def get_next_unit(user_id: str, available_minutes: int | None = None) -> dict | None:
    """Return the highest-scoring unit the user should study next.

    If available_minutes is not provided, falls back to the plan's
    preferred_session_minutes (set during onboarding).
    """
    plan = await get_plan(user_id)
    if not plan:
        return None

    # Use plan-level session preference when caller doesn't specify
    if available_minutes is None:
        plan_default = plan.get("preferred_session_minutes")
        if plan_default:
            available_minutes = int(plan_default)

    candidates = await get_candidate_units(user_id, plan)
    if not candidates:
        return None

    # Filter by hard prerequisites (cache per concept to avoid duplicate queries)
    prereq_cache: dict[str, bool] = {}
    eligible = []
    for c in candidates:
        concept_id = c["unit"].get("concept_id")
        if concept_id not in prereq_cache:
            prereq_cache[concept_id] = await check_prereqs_met(user_id, concept_id)
        if prereq_cache[concept_id]:
            eligible.append(c)

    if not eligible:
        return None

    best_score = -1.0
    best_item = None
    best_breakdown: dict = {}
    for c in eligible:
        score, breakdown = _score_unit(c["unit"], c["mastery"], plan, available_minutes)
        if score > best_score:
            best_score = score
            best_item = c
            best_breakdown = breakdown

    if best_item is None:
        return None

    return {
        "unit": best_item["unit"],
        "mastery": best_item["mastery"],
        "score": best_score,
        "score_breakdown": best_breakdown,
        "plan_summary": {
            "daily_target": float(plan.get("daily_target", 0)),
            "earned_credits": float(plan.get("earned_credits", 0)),
            "total_credits": float(plan.get("total_credits", 0)),
            "learning_style": plan.get("learning_style", "mixed"),
            "motivation": plan.get("motivation", "curiosity"),
        },
    }


async def compute_plan_credits(concept_ids: list[str], user_id: str) -> dict:
    """Calculate total and earned credits based on mastery gaps.

    credits_needed = base_credits * gap  (gap = target_mastery - current_K)
    Pre-seeded mastery (known concepts) is already reflected in current_K.
    """
    from core.db import run_query

    if not concept_ids:
        return {"total_credits": 0.0, "earned_credits": 0.0}

    rows = await run_query(
        """
        MATCH (c:LConcept)
        WHERE c.id IN $concept_ids
        OPTIONAL MATCH (m:LMastery {user_id: $uid, node_id: c.id})
        RETURN coalesce(c.base_credits, 5.0) AS base_credits,
               coalesce(m.K, 0.0) AS current_K
        """,
        {"concept_ids": concept_ids, "uid": user_id},
    )

    total = sum(float(r["base_credits"]) for r in rows)
    earned = sum(float(r["base_credits"]) * float(r["current_K"]) for r in rows)
    return {"total_credits": round(total, 2), "earned_credits": round(earned, 2)}
