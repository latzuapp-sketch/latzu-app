"""Just-in-time study content generation.

Content is generated for individual tasks *separately* from their metadata.
The study agent creates the plan (phases, tasks, dates) upfront, then generates
content for the FIRST task immediately. Each subsequent task's content is
generated in the background the moment the previous task is completed, using
performance data from that outcome to adapt difficulty and focus.

Content types:
  quiz      → structured questions array (isCorrect, explanation per question)
  flashcard → creates a real (:Deck)+(:Flashcard) SRS graph + returns cards array
  lesson    → structured markdown with key concepts and estimated read time
  reading   → article / passage markdown
  practice  → problem/exercise description

All content is persisted in (:StudyContent) nodes keyed by task_id.
"""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from core.config import get_settings
from core.db import run_query, run_write

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ─── Neo4j CRUD ────────────────────────────────────────────────────────────────

async def save_content(
    task_id: str,
    content_type: str,
    content_data: dict,
    based_on_outcome_id: str | None = None,
) -> str:
    content_id = str(uuid.uuid4())
    await run_write(
        """
        MERGE (c:StudyContent {task_id: $task_id})
        SET c.id = $id,
            c.content_type = $ctype,
            c.content = $content,
            c.based_on_outcome = $outcome,
            c.generated_at = $now
        """,
        {
            "task_id": task_id,
            "id": content_id,
            "ctype": content_type,
            "content": json.dumps(content_data),
            "outcome": based_on_outcome_id or "",
            "now": _now(),
        },
    )
    return content_id


async def get_content(task_id: str) -> dict | None:
    rows = await run_query(
        """
        MATCH (c:StudyContent {task_id: $task_id})
        RETURN c.id AS id, c.content_type AS content_type,
               c.content AS content, c.based_on_outcome AS based_on_outcome,
               c.generated_at AS generated_at
        """,
        {"task_id": task_id},
    )
    if not rows:
        return None
    r = rows[0]
    raw = r.get("content") or "{}"
    try:
        content = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        content = {}
    return {
        "task_id": task_id,
        "content_type": r.get("content_type", ""),
        "content": content,
        "based_on_outcome": r.get("based_on_outcome") or None,
        "generated_at": r.get("generated_at", ""),
    }


# ─── Content generators ────────────────────────────────────────────────────────

async def _generate_quiz(
    topic: str,
    plan_context: str,
    adaptation_notes: str,
) -> dict:
    from apps.ai.services.gemini import generate_json
    settings = get_settings()

    prompt = f"""Generate a quiz with 8 multiple-choice questions about: "{topic}"

Plan context: {plan_context}
{f"Adaptation notes (based on previous performance): {adaptation_notes}" if adaptation_notes else ""}

Return a JSON object with EXACTLY this structure:
{{
  "questions": [
    {{
      "text": "question text here",
      "options": [
        {{"label": "a", "text": "option A text", "isCorrect": false}},
        {{"label": "b", "text": "option B text", "isCorrect": true}},
        {{"label": "c", "text": "option C text", "isCorrect": false}},
        {{"label": "d", "text": "option D text", "isCorrect": false}}
      ],
      "explanation": "brief explanation of why the correct answer is right"
    }}
  ]
}}

Rules:
- Exactly 8 questions
- Each question has exactly 4 options labeled a, b, c, d
- Exactly ONE option per question has isCorrect: true
- Questions progress from basic recall → conceptual understanding → application
- Write in Spanish
- If adaptation notes mention weak areas, weight extra questions on those areas
- Keep each explanation under 80 words
"""
    data = await generate_json(prompt, model_name=settings.content_model_name, temperature=0.5)
    if not isinstance(data, dict) or "questions" not in data:
        raise ValueError("Quiz generation returned invalid format")
    return data


async def _generate_lesson(
    topic: str,
    plan_context: str,
    adaptation_notes: str,
) -> dict:
    from apps.ai.services.gemini import generate
    settings = get_settings()

    prompt = f"""Crea una lección completa en español sobre: "{topic}"

Contexto del plan: {plan_context}
{f"Notas de adaptación (rendimiento previo): {adaptation_notes}" if adaptation_notes else ""}

Escribe la lección en Markdown con esta estructura:
# {topic}
## Introducción
## Conceptos Clave
## Aplicación Práctica
## Resumen
## Para Reflexionar

REGLAS CRÍTICAS DE FORMATO — léelas antes de escribir:
1. Los bloques de código van SIEMPRE inmediatamente después del concepto o explicación que ilustran.
   Ejemplo correcto:
   Las listas se crean con corchetes:
   ```python
   frutas = ["manzana", "pera"]
   ```
   Otro texto continúa aquí...

2. NUNCA crees secciones o sub-secciones llamadas "Código", "Ejemplo de Código", "Fragmento", ni similares.
   El código es parte del flujo del texto, no un capítulo aparte.

3. Usa ```lenguaje para bloques multilínea y `backticks` para código inline corto.
4. Si hay matemáticas: LaTeX inline ($...$) o bloque ($$...$$).
5. Nivel: principiante a intermedio, salvo que las notas de adaptación indiquen otro nivel.
6. Extensión objetivo: 800-1200 palabras.
"""
    content = await generate(prompt, model_name=settings.content_model_name, temperature=0.5)

    key_concepts_prompt = f"""From this lesson about "{topic}", extract 4-7 key concepts as a JSON array of strings.
Lesson excerpt: {content[:500]}
Return only the JSON array, e.g. ["concept1", "concept2"]"""
    try:
        from apps.ai.services.gemini import generate_json
        concepts = await generate_json(key_concepts_prompt, model_name=settings.content_model_name)
        if not isinstance(concepts, list):
            concepts = []
    except Exception:
        concepts = []

    words = len(content.split())
    estimated_minutes = max(5, round(words / 200))

    return {
        "title": topic,
        "content": content,
        "key_concepts": concepts[:7],
        "estimated_minutes": estimated_minutes,
    }


async def _generate_flashcards(
    topic: str,
    user_id: str,
    plan_context: str,
    adaptation_notes: str,
) -> dict:
    from apps.ai.services.gemini import generate_json
    from apps.ai.services.srs import create_deck, create_flashcard
    settings = get_settings()

    prompt = f"""Generate 12 flashcards in Spanish for studying: "{topic}"

Plan context: {plan_context}
{f"Adaptation notes: {adaptation_notes}" if adaptation_notes else ""}

Return a JSON array:
[
  {{"front": "concept or question", "back": "definition or answer"}},
  ...
]

Rules:
- Exactly 12 cards
- Front: concise concept/question (under 15 words)
- Back: clear, complete answer (under 30 words)
- Cover the topic breadth: definitions, examples, comparisons, applications
- If adaptation notes mention weak areas, add extra cards on those
- Write in Spanish
"""
    cards_raw = await generate_json(prompt, model_name=settings.content_model_name, temperature=0.5)
    if not isinstance(cards_raw, list):
        raise ValueError("Flashcard generation returned invalid format")

    cards = [
        {"front": str(c.get("front", "")).strip(), "back": str(c.get("back", "")).strip()}
        for c in cards_raw if c.get("front") and c.get("back")
    ][:12]

    deck = await create_deck(user_id=user_id, name=topic, description=plan_context[:80], color="teal")
    for card in cards:
        try:
            await create_flashcard(deck["id"], card["front"], card["back"])
        except Exception as exc:
            logger.warning("Failed to create flashcard in deck %s: %s", deck["id"], exc)

    return {"deck_id": deck["id"], "deck_name": topic, "cards": cards}


async def _generate_practice(
    topic: str,
    plan_context: str,
    adaptation_notes: str,
) -> dict:
    from apps.ai.services.gemini import generate
    settings = get_settings()

    prompt = f"""Create a practical exercise in Spanish about: "{topic}"

Plan context: {plan_context}
{f"Adaptation notes: {adaptation_notes}" if adaptation_notes else ""}

Structure:
# Ejercicio: {topic}
## Descripción del problema
(clear problem statement)
## Lo que debes entregar
(expected output/deliverable)
## Datos de entrada / recursos
(sample inputs, constraints, or starting code if applicable)
## Criterios de evaluación
(what makes a good solution)

Be specific. Avoid vague instructions.
"""
    content = await generate(prompt, model_name=settings.content_model_name, temperature=0.5)
    return {"title": f"Ejercicio: {topic}", "content": content}


# ─── Main entry point ──────────────────────────────────────────────────────────

async def task_has_content(task_id: str) -> bool:
    rows = await run_query(
        "MATCH (c:StudyContent {task_id: $task_id}) RETURN c.id AS id LIMIT 1",
        {"task_id": task_id},
    )
    return bool(rows)


async def generate_content_for_task(
    task_id: str,
    user_id: str,
    adaptation_notes: str | None = None,
    based_on_outcome_id: str | None = None,
    force_regenerate: bool = False,
) -> dict:
    """Generate and persist content for a task. Returns a summary dict.

    If content already exists and force_regenerate is False, returns the cached content.
    """
    if not force_regenerate:
        existing = await get_content(task_id)
        if existing:
            logger.info("Content already exists for task %s — returning cached", task_id)
            ctype = existing.get("content_type", "")
            data = existing.get("content", {})
            if ctype == "quiz":
                return {"task_id": task_id, "content_type": ctype, "questions_generated": len(data.get("questions", [])), "generated": False, "cached": True}
            elif ctype == "flashcard":
                return {"task_id": task_id, "content_type": ctype, "deck_id": data.get("deck_id"), "cards_generated": len(data.get("cards", [])), "generated": False, "cached": True}
            else:
                return {"task_id": task_id, "content_type": ctype, "word_count": len(data.get("content", "").split()), "generated": False, "cached": True}

    # Fetch task metadata
    rows = await run_query(
        "MATCH (t:EntityInstance {id: $id}) RETURN t.properties AS props",
        {"id": task_id},
    )
    if not rows:
        return {"error": f"Task {task_id} not found", "generated": False}

    raw = rows[0].get("props", "{}")
    try:
        props = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        props = {}

    title = props.get("title", "")
    content_type = props.get("contentType") or props.get("category") or "lesson"
    plan_id = props.get("planId") or ""

    # Build plan context string
    plan_context = ""
    if plan_id:
        plan_rows = await run_query(
            "MATCH (e:EntityInstance:ActionPlan {id: $id}) RETURN e.properties AS props",
            {"id": plan_id},
        )
        if plan_rows:
            try:
                pp = json.loads(plan_rows[0]["props"]) if isinstance(plan_rows[0]["props"], str) else plan_rows[0]["props"]
                plan_context = f"Study plan: {pp.get('title', '')}. Goal: {pp.get('goal', '')}"
            except Exception:
                pass

    notes = adaptation_notes or ""

    logger.info("Generating %s content for task %s: %r", content_type, task_id, title)
    try:
        if content_type in ("quiz",):
            content_data = await _generate_quiz(title, plan_context, notes)
        elif content_type in ("flashcard",):
            content_data = await _generate_flashcards(title, user_id, plan_context, notes)
        elif content_type in ("practice",):
            content_data = await _generate_practice(title, plan_context, notes)
        else:  # lesson, reading, video, task
            content_data = await _generate_lesson(title, plan_context, notes)

        await save_content(task_id, content_type, content_data, based_on_outcome_id)
        logger.info("Content saved for task %s (%s)", task_id, content_type)

        # Summary for the agent
        if content_type == "quiz":
            q_count = len(content_data.get("questions", []))
            return {"task_id": task_id, "content_type": "quiz", "questions_generated": q_count, "generated": True}
        elif content_type == "flashcard":
            return {
                "task_id": task_id,
                "content_type": "flashcard",
                "deck_id": content_data.get("deck_id"),
                "cards_generated": len(content_data.get("cards", [])),
                "generated": True,
            }
        else:
            word_count = len(content_data.get("content", "").split())
            return {"task_id": task_id, "content_type": content_type, "word_count": word_count, "generated": True}

    except Exception as exc:
        logger.error("Content generation failed for task %s: %s", task_id, exc)
        return {"error": str(exc), "generated": False}


# ─── Next-task background trigger ─────────────────────────────────────────────

def _build_adaptation_notes(outcome_type: str, outcome_data: dict) -> str:
    """Translate a study outcome into adaptation guidance for the next task."""
    if outcome_type == "quiz":
        pct = outcome_data.get("score_pct", 0)
        correct = outcome_data.get("score_correct", 0)
        total = outcome_data.get("score_total", 0)
        if pct >= 80:
            return (
                f"El estudiante dominó bien el tema anterior (quiz: {correct}/{total}, {pct}%). "
                "Puedes aumentar la dificultad en esta tarea — incluye conceptos más avanzados y preguntas de aplicación."
            )
        elif pct >= 60:
            return (
                f"El estudiante tuvo un desempeño intermedio en la tarea anterior (quiz: {correct}/{total}, {pct}%). "
                "Equilibra refuerzo de conceptos básicos con avance al siguiente tema."
            )
        else:
            return (
                f"El estudiante tuvo dificultades en la tarea anterior (quiz: {correct}/{total}, {pct}%). "
                "Empieza con una revisión rápida de los conceptos fundamentales del tema anterior, "
                "añade más ejemplos básicos, y avanza despacio al nuevo material."
            )
    elif outcome_type == "flashcard":
        cards = outcome_data.get("cards_reviewed", 0)
        return f"El estudiante completó una sesión de {cards} flashcards. Ajusta la dificultad según su historial de repaso."
    elif outcome_type == "reading":
        return "El estudiante completó una lectura. Puedes asumir familiaridad con el tema — prioriza aplicación sobre definiciones."
    return ""


async def generate_next_task_content(
    user_id: str,
    completed_task_id: str,
    outcome_type: str,
    outcome_data: dict,
    outcome_id: str,
) -> None:
    """Find the next pending task in the same plan and generate its content."""
    try:
        rows = await run_query(
            "MATCH (t:EntityInstance {id: $id}) RETURN t.properties AS props",
            {"id": completed_task_id},
        )
        if not rows:
            return
        try:
            props = json.loads(rows[0]["props"]) if isinstance(rows[0]["props"], str) else rows[0]["props"]
        except Exception:
            return

        plan_id = props.get("planId")
        if not plan_id:
            return

        # Find next todo task in the same plan (ordered by dueDate, then createdAt)
        next_rows = await run_query(
            """
            MATCH (t:EntityInstance:PlanningTask)
            WHERE t.properties CONTAINS $plan_id AND t.properties CONTAINS $uid
            RETURN t.id AS id, t.properties AS props, t.created_at AS created_at
            ORDER BY t.created_at ASC
            LIMIT 200
            """,
            {"plan_id": plan_id, "uid": user_id},
        )

        candidates = []
        for r in next_rows:
            try:
                tp = json.loads(r["props"]) if isinstance(r["props"], str) else r["props"]
            except Exception:
                continue
            if tp.get("planId") != plan_id or tp.get("userId") != user_id:
                continue
            if tp.get("status") == "done":
                continue
            if r["id"] == completed_task_id:
                continue
            candidates.append({"id": r["id"], "props": tp, "created_at": r.get("created_at", "")})

        if not candidates:
            logger.info("No pending tasks found in plan %s to pre-generate content for", plan_id)
            return

        # Sort by dueDate ascending, fall back to createdAt; take up to 3
        candidates.sort(key=lambda x: (x["props"].get("dueDate") or "9999", x["created_at"]))
        next_three = candidates[:3]

        adaptation_notes = _build_adaptation_notes(outcome_type, outcome_data)

        # Collect tasks that don't have content yet
        to_generate: list[tuple[str, str | None, str | None]] = []
        for i, task in enumerate(next_three):
            existing = await get_content(task["id"])
            if existing:
                logger.info("Content already exists for task %s — skipping", task["id"])
                continue
            # Only the first task gets adaptation notes and the outcome link
            notes = adaptation_notes if i == 0 else None
            oid = outcome_id if i == 0 else None
            to_generate.append((task["id"], notes, oid))

        if not to_generate:
            return

        logger.info(
            "Pre-generating content for %d tasks in plan %s (first adaptation: %s)",
            len(to_generate), plan_id, adaptation_notes[:60] if adaptation_notes else "none",
        )
        import asyncio as _asyncio
        await _asyncio.gather(*[
            generate_content_for_task(
                task_id=tid,
                user_id=user_id,
                adaptation_notes=notes,
                based_on_outcome_id=oid,
            )
            for tid, notes, oid in to_generate
        ])

    except Exception as exc:
        logger.warning("Background next-task content generation failed: %s", exc)
