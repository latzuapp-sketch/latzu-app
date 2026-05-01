"""LLM-powered onboarding: parse free text → create adaptive learning plan."""
import json
import logging
from datetime import UTC, datetime, timedelta

from apps.ai.services.learning.engine import compute_plan_credits
from apps.ai.services.learning.graph import upsert_mastery, upsert_plan
from apps.ai.services.llm import generate_json
from core.db import run_query

logger = logging.getLogger(__name__)


# ─── LLM extraction ───────────────────────────────────────────────────────────

async def parse_onboarding_text(text: str) -> dict:
    """Use the LLM to extract rich structured intent from the user's free-text description."""
    prompt = f"""Analiza este texto de un estudiante que quiere iniciar un plan de aprendizaje.

Texto: "{text}"

Devuelve exactamente este JSON (sin markdown, sin explicaciones):
{{
  "domain_hint": "tema principal del dominio (ej: Python, Machine Learning, Álgebra lineal)",
  "objective_hint": "objetivo concreto si se menciona, sino igual que domain_hint",
  "experience_level": "beginner | intermediate | advanced",
  "hours_per_day": 1.0,
  "days_available": 30,
  "target_mastery": 0.8,
  "learning_style": "reading | practice | mixed",
  "motivation": "exam | job | project | curiosity",
  "preferred_session_minutes": 30,
  "content_language": "es | en",
  "known_concepts": ["concepto que ya domina", "otro concepto conocido"],
  "weak_areas": ["área donde se siente débil", "otro tema difícil"]
}}

Reglas de extracción:
- domain_hint: el tema más amplio; usar el idioma del texto.
- objective_hint: subtema o meta concreta si se menciona; si no, igual que domain_hint.
- experience_level: inferir del contexto ("soy principiante", "llevo años", etc.); "beginner" por defecto.
- hours_per_day: número decimal de horas disponibles al día; 1.0 por defecto.
- days_available: días hasta el examen, plazo o meta; 30 por defecto.
- target_mastery: qué tan bien quiere dominar el tema (0.0–1.0); 0.8 por defecto.
- learning_style:
    "reading"  → prefiere estudiar teoría, leer explicaciones, escuchar
    "practice" → prefiere ejercicios, proyectos, código, problemas prácticos
    "mixed"    → mezcla de ambos (por defecto)
- motivation:
    "exam"       → tiene un examen o certificación próxima
    "job"        → necesita el conocimiento para su trabajo o carrera
    "project"    → tiene un proyecto concreto que quiere construir
    "curiosity"  → aprende por interés o hobby (por defecto)
- preferred_session_minutes: duración preferida de cada sesión en minutos; 30 por defecto.
- content_language: idioma en que quiere recibir el contenido (inferir del texto); "es" por defecto.
- known_concepts: lista de temas/conceptos que el usuario menciona ya conocer o dominar.
  Ej: "ya sé álgebra", "tengo experiencia en SQL" → ["álgebra", "SQL"]
  Si no menciona nada → lista vacía [].
- weak_areas: lista de subtemas donde el usuario se siente débil, tiene dudas o quiere reforzar.
  Ej: "me cuesta la recursión", "soy malo en estadística" → ["recursión", "estadística"]
  Si no menciona nada → lista vacía [].
"""
    result = await generate_json(prompt, temperature=0.1)
    if not isinstance(result, dict):
        return _default_parsed(text)

    result.setdefault("domain_hint", text[:60])
    result.setdefault("objective_hint", result.get("domain_hint", text[:60]))
    result.setdefault("experience_level", "beginner")
    result.setdefault("hours_per_day", 1.0)
    result.setdefault("days_available", 30)
    result.setdefault("target_mastery", 0.8)
    result.setdefault("learning_style", "mixed")
    result.setdefault("motivation", "curiosity")
    result.setdefault("preferred_session_minutes", 30)
    result.setdefault("content_language", "es")
    if not isinstance(result.get("known_concepts"), list):
        result["known_concepts"] = []
    if not isinstance(result.get("weak_areas"), list):
        result["weak_areas"] = []

    # Sanitise numeric fields
    result["hours_per_day"] = float(result["hours_per_day"])
    result["days_available"] = int(result["days_available"])
    result["target_mastery"] = float(result["target_mastery"])
    result["preferred_session_minutes"] = int(result["preferred_session_minutes"])

    return result


def _default_parsed(text: str) -> dict:
    return {
        "domain_hint": text[:60],
        "objective_hint": text[:60],
        "experience_level": "beginner",
        "hours_per_day": 1.0,
        "days_available": 30,
        "target_mastery": 0.8,
        "learning_style": "mixed",
        "motivation": "curiosity",
        "preferred_session_minutes": 30,
        "content_language": "es",
        "known_concepts": [],
        "weak_areas": [],
    }


# ─── Graph matching ───────────────────────────────────────────────────────────

async def _find_best_match(rows: list[dict], hint: str, name_fields: list[str]) -> dict | None:
    """Token-overlap search against a list of dicts."""
    hint_words = set(hint.lower().split())
    best, best_score = None, 0
    for r in rows:
        combined = " ".join(str(r.get(f, "")) for f in name_fields).lower()
        score = len(hint_words & set(combined.split()))
        if score > best_score:
            best_score, best = score, r
    return best


async def find_matching_objective(hint: str) -> dict | None:
    rows = await run_query("MATCH (o:LObjective) RETURN o {.*} AS obj LIMIT 200", {})
    candidates = [dict(r["obj"]) for r in rows]
    return await _find_best_match(candidates, hint, ["name", "description"])


async def find_matching_domain(hint: str) -> dict | None:
    rows = await run_query("MATCH (d:LDomain) RETURN d {.*} AS dom LIMIT 100", {})
    candidates = [dict(r["dom"]) for r in rows]
    return await _find_best_match(candidates, hint, ["name", "description"])


async def _find_matching_concepts(hints: list[str], concept_ids: list[str]) -> list[str]:
    """Map free-text hints to LConcept IDs from within the plan's concept set.

    Uses token-overlap — same strategy as objective/domain matching.
    Each hint is matched independently; returns deduplicated matched IDs.
    """
    if not hints or not concept_ids:
        return []

    rows = await run_query(
        "MATCH (c:LConcept) WHERE c.id IN $ids RETURN c.id AS id, c.name AS name",
        {"ids": concept_ids},
    )
    if not rows:
        return []

    matched: set[str] = set()
    for hint in hints:
        hint_words = set(hint.lower().split())
        best_id, best_score = None, 0
        for r in rows:
            name_words = set(r["name"].lower().split())
            score = len(hint_words & name_words)
            if score > best_score:
                best_score, best_id = score, r["id"]
        if best_id and best_score > 0:
            matched.add(best_id)

    return list(matched)


async def generate_topic_suggestions(topic: str, experience_level: str = "beginner") -> dict:
    """Generate intelligent suggestions for a topic: recommended defaults + concept examples.

    Used by the frontend to pre-populate form fields and show clickable chips.
    """
    prompt = f"""Eres un experto en diseño de currículos de aprendizaje adaptativo.
Analiza este tema y genera sugerencias personalizadas para un estudiante.

Tema: "{topic}"
Nivel: {experience_level}

Devuelve exactamente este JSON (sin markdown):
{{
  "known_concept_examples": ["concepto1", "concepto2", "concepto3", "concepto4", "concepto5"],
  "weak_area_examples": ["área1", "área2", "área3", "área4"],
  "recommended_session_minutes": 30,
  "recommended_hours_per_day": 1.0,
  "recommended_days": 30,
  "difficulty_note": "Frase corta y motivadora sobre la curva de aprendizaje de este tema",
  "style_hint": "reading | practice | mixed",
  "topic_tags": ["tag1", "tag2", "tag3"]
}}

Reglas estrictas:
- known_concept_examples: 5 prerrequisitos o conceptos base que alguien de nivel {experience_level}
  probablemente ya conoce dentro de este tema. Cortos y específicos (1-3 palabras cada uno).
- weak_area_examples: 4 subtemas donde los estudiantes de este nivel suelen atascarse.
  Cortos y específicos (1-4 palabras cada uno).
- recommended_session_minutes: sesión óptima para este tipo de contenido.
  Conceptual/teórico → 30-45 min. Práctico/código → 45-60 min. Matemáticas → 25-40 min.
- recommended_hours_per_day: horas diarias razonables para aprender esto bien (0.5-3.0).
- recommended_days: plazo razonable para alcanzar nivel {experience_level}→siguiente nivel.
- difficulty_note: máximo 12 palabras, motivadora, menciona algo específico del tema.
- style_hint: "practice" si el tema es código/ejercicios/cálculo; "reading" si es teoría/conceptos;
  "mixed" en general.
- topic_tags: 3 etiquetas de área de conocimiento (ej. "Programación", "IA", "Matemáticas")."""

    try:
        result = await generate_json(prompt, temperature=0.3)
        if not isinstance(result, dict):
            return _default_suggestions(topic)

        # Sanitise list fields
        for key in ("known_concept_examples", "weak_area_examples", "topic_tags"):
            if not isinstance(result.get(key), list):
                result[key] = []
            result[key] = [str(v) for v in result[key]]

        # Clamp numeric fields
        result["recommended_session_minutes"] = int(
            max(15, min(90, result.get("recommended_session_minutes", 30)))
        )
        result["recommended_hours_per_day"] = float(
            max(0.5, min(4.0, result.get("recommended_hours_per_day", 1.0)))
        )
        result["recommended_days"] = int(
            max(7, min(90, result.get("recommended_days", 30)))
        )
        result.setdefault("difficulty_note", "")
        result.setdefault("style_hint", "mixed")

        return result
    except Exception as exc:
        logger.warning("Topic suggestions failed for %r: %s", topic, exc)
        return _default_suggestions(topic)


def _default_suggestions(topic: str) -> dict:
    return {
        "known_concept_examples": [],
        "weak_area_examples": [],
        "recommended_session_minutes": 30,
        "recommended_hours_per_day": 1.0,
        "recommended_days": 30,
        "difficulty_note": f"Listo para empezar con {topic[:30]}.",
        "style_hint": "mixed",
        "topic_tags": [],
    }


async def bfs_concept_ids(objective_id: str) -> list[str]:
    """Return all concept IDs reachable from an objective via REQUIRES (transitively)."""
    rows = await run_query(
        """
        MATCH (o:LObjective {id: $oid})-[:REQUIRES*1..10]->(c:LConcept)
        RETURN DISTINCT c.id AS concept_id
        """,
        {"oid": objective_id},
    )
    return [r["concept_id"] for r in rows]


# ─── Mastery pre-seeding ──────────────────────────────────────────────────────

async def _seed_known_concepts(user_id: str, concept_ids: list[str]) -> int:
    """Pre-seed LMastery with K=0.9 for concepts the user already knows.

    This effectively removes them from the engine's candidate pool (K ≥ 0.85 → skipped),
    so the user won't be shown units they've told us they already master.
    Stability is set high so retention decays slowly.
    """
    count = 0
    for cid in concept_ids:
        await upsert_mastery(user_id, cid, "concept", {
            "K": 0.9,
            "C": 0.85,
            "R": 0.9,
            "A": 0.75,
            "bkt_p": 0.9,
            "stability": 4.0,   # high stability → slow forgetting
            "last_attempt_at": datetime.now(UTC).isoformat(),
        })
        count += 1
    if count:
        logger.info("Pre-seeded %d known concepts for user %s", count, user_id)
    return count


async def _seed_weak_concepts(user_id: str, concept_ids: list[str]) -> int:
    """Pre-seed LMastery with low stability for weak areas.

    Low stability means the Ebbinghaus curve decays faster after each review,
    so the engine schedules these concepts for more frequent revisits.
    K starts at 0 — the user is not considered to know them yet.
    """
    count = 0
    for cid in concept_ids:
        existing = await run_query(
            "MATCH (m:LMastery {mastery_key: $key}) RETURN m.K AS K",
            {"key": f"{user_id}::{cid}"},
        )
        # Only seed if not already tracked (don't overwrite real progress)
        if not existing:
            await upsert_mastery(user_id, cid, "concept", {
                "K": 0.0,
                "C": 0.0,
                "R": 0.0,
                "A": 0.0,
                "bkt_p": 0.0,
                "stability": 0.3,  # low stability → needs frequent review
                "last_attempt_at": None,
            })
            count += 1
    if count:
        logger.info("Seeded %d weak-area concepts with low stability for user %s", count, user_id)
    return count


# ─── Plan creation ────────────────────────────────────────────────────────────

async def create_learning_plan(user_id: str, parsed: dict) -> dict:
    """Build or replace the user's active learning plan from parsed onboarding data."""

    # 1. Locate the best matching objective or domain in the graph
    objective = await find_matching_objective(parsed.get("objective_hint", ""))
    if not objective:
        domain = await find_matching_domain(parsed.get("domain_hint", ""))
        if not domain:
            return {
                "error": (
                    "No se encontró un dominio de conocimiento para ese tema. "
                    "Pide al administrador que agregue el dominio al grafo con el script de seed."
                ),
                "created": False,
            }
        obj_rows = await run_query(
            "MATCH (o:LObjective {domain_id: $did}) RETURN o {.*} AS obj LIMIT 1",
            {"did": domain["id"]},
        )
        if not obj_rows:
            return {
                "error": f"El dominio '{domain['name']}' no tiene objetivos definidos aún.",
                "created": False,
            }
        objective = dict(obj_rows[0]["obj"])

    # 2. BFS to collect all required concepts
    concept_ids = await bfs_concept_ids(objective["id"])
    if not concept_ids:
        return {
            "error": f"El objetivo '{objective.get('name', '')}' no tiene conceptos asociados.",
            "created": False,
        }

    # 3. Pre-seed mastery from onboarding signals (before credit calc so credits reflect them)
    known_hints: list[str] = parsed.get("known_concepts", [])
    weak_hints: list[str] = parsed.get("weak_areas", [])

    known_ids = await _find_matching_concepts(known_hints, concept_ids)
    weak_ids = await _find_matching_concepts(
        weak_hints,
        # Don't mark the same concept as both known and weak
        [c for c in concept_ids if c not in known_ids],
    )

    known_seeded = await _seed_known_concepts(user_id, known_ids)
    weak_seeded = await _seed_weak_concepts(user_id, weak_ids)

    # 4. Calculate credits (already accounts for pre-seeded mastery)
    credits = await compute_plan_credits(concept_ids, user_id)

    # 5. Build plan timing
    hours_per_day = float(parsed.get("hours_per_day", 1.0))
    days_available = int(parsed.get("days_available", 30))
    preferred_session_minutes = int(parsed.get("preferred_session_minutes", 30))
    # 5 credits ≈ 1 study hour
    daily_target = round(5.0 * hours_per_day, 2)

    now = datetime.now(UTC)
    plan_data = {
        "objective_id": objective["id"],
        "objective_name": objective.get("name", ""),
        "concept_ids": concept_ids,
        "total_credits": credits["total_credits"],
        "earned_credits": credits["earned_credits"],
        "daily_target": daily_target,
        "hours_per_day": hours_per_day,
        "days_available": days_available,
        "preferred_session_minutes": preferred_session_minutes,
        "experience_level": parsed.get("experience_level", "beginner"),
        "target_mastery": float(parsed.get("target_mastery", 0.8)),
        "learning_style": parsed.get("learning_style", "mixed"),
        "motivation": parsed.get("motivation", "curiosity"),
        "content_language": parsed.get("content_language", "es"),
        "known_concept_ids": json.dumps(known_ids),
        "weak_concept_ids": json.dumps(weak_ids),
        "start_date": now.isoformat(),
        "end_date": (now + timedelta(days=days_available)).isoformat(),
    }

    plan_id = await upsert_plan(user_id, plan_data)

    return {
        "plan_id": plan_id,
        "objective": objective.get("name", ""),
        "concept_count": len(concept_ids),
        "total_credits": credits["total_credits"],
        "earned_credits": credits["earned_credits"],
        "daily_target": daily_target,
        "days_available": days_available,
        "end_date": plan_data["end_date"],
        "learning_style": plan_data["learning_style"],
        "motivation": plan_data["motivation"],
        "preferred_session_minutes": preferred_session_minutes,
        "content_language": plan_data["content_language"],
        "known_concepts_matched": known_seeded,
        "weak_areas_matched": weak_seeded,
        "created": True,
    }
