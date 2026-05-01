#!/usr/bin/env python3
"""
Book Enrichment Pipeline
========================
Generates structured educational content for every book in book_catalog.json
using Gemini, with intelligent tagging and Neo4j knowledge graph integration.

Run from project root:
    poetry run python scripts/enrich_books.py               # enrich all pending
    poetry run python scripts/enrich_books.py --limit 5     # first 5 pending
    poetry run python scripts/enrich_books.py --id deep-work  # one book
    poetry run python scripts/enrich_books.py --concurrency 4
    poetry run python scripts/enrich_books.py --push-graph  # write to Neo4j
    poetry run python scripts/enrich_books.py --force       # re-generate all
    poetry run python scripts/enrich_books.py --dry-run     # no API calls

Output (scripts/output/):
    checkpoint.json          — per-book state (enriched / error)
    books_enriched.json      — all enriched data (full)
    curated_books.ts         — TypeScript ready to use
    graph_import.json        — KnowledgeNodes + relationships for Neo4j
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# ─── Project root on path ─────────────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).parent.resolve()
PROJECT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)  # pydantic-settings picks up .env from cwd

from core.config import get_settings  # noqa: E402
from apps.ai.services.llm import generate_json  # noqa: E402

# ─── Paths ────────────────────────────────────────────────────────────────────
CATALOG_PATH = SCRIPT_DIR / "book_catalog.json"
OUTPUT_DIR = SCRIPT_DIR / "output"
CHECKPOINT_PATH = OUTPUT_DIR / "checkpoint.json"
ENRICHED_JSON_PATH = OUTPUT_DIR / "books_enriched.json"
TS_OUTPUT_PATH = OUTPUT_DIR / "curated_books.ts"
GRAPH_PATH = OUTPUT_DIR / "graph_import.json"

# ─── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("enrich")

# ─── Tag taxonomy ─────────────────────────────────────────────────────────────
# Maps synonyms / variations to canonical tag IDs used across the graph.
TAG_ALIASES: dict[str, str] = {
    "hábitos": "habitos",
    "habito": "habitos",
    "habit": "habitos",
    "habits": "habitos",
    "productividad": "productividad",
    "productivity": "productividad",
    "mentalidad": "mentalidad",
    "mindset": "mentalidad",
    "finanzas": "finanzas",
    "finance": "finanzas",
    "finances": "finanzas",
    "negocios": "negocios",
    "business": "negocios",
    "liderazgo": "liderazgo",
    "leadership": "liderazgo",
    "sistemas": "sistemas",
    "systems": "sistemas",
    "identidad": "identidad",
    "identity": "identidad",
    "foco": "foco",
    "focus": "foco",
    "atención": "foco",
    "concentración": "foco",
    "procrastinación": "procrastinacion",
    "procrastination": "procrastinacion",
    "flow": "flujo",
    "flujo": "flujo",
    "fluir": "flujo",
    "decisiones": "toma-de-decisiones",
    "decision-making": "toma-de-decisiones",
    "toma de decisiones": "toma-de-decisiones",
    "psicología": "psicologia-conductual",
    "psicologia": "psicologia-conductual",
    "behavioral psychology": "psicologia-conductual",
    "neurociencia": "neurociencia",
    "neuroscience": "neurociencia",
    "relaciones": "relaciones-interpersonales",
    "interpersonal": "relaciones-interpersonales",
    "emprendimiento": "emprendimiento",
    "entrepreneurship": "emprendimiento",
    "startup": "emprendimiento",
    "inversión": "inversion",
    "inversion": "inversion",
    "investing": "inversion",
    "inversión en valor": "value-investing",
    "valor": "value-investing",
    "value investing": "value-investing",
    "aprendizaje": "aprendizaje",
    "learning": "aprendizaje",
    "innovación": "innovacion",
    "innovation": "innovacion",
    "cultura organizacional": "cultura-organizacional",
    "organizational culture": "cultura-organizacional",
    "resiliencia": "resiliencia",
    "resilience": "resiliencia",
    "propósito": "proposito",
    "significado": "proposito",
    "meaning": "proposito",
    "purpose": "proposito",
    "bienestar": "bienestar",
    "wellbeing": "bienestar",
    "felicidad": "bienestar",
    "estoicismo": "estoicismo",
    "stoicism": "estoicismo",
    "filosofía": "filosofia",
    "philosophy": "filosofia",
    "autocontrol": "autocontrol",
    "self-control": "autocontrol",
    "disciplina": "autocontrol",
    "motivación": "motivacion",
    "motivation": "motivacion",
    "cambio": "cambio",
    "change": "cambio",
    "comportamiento": "comportamiento",
    "behavior": "comportamiento",
    "sesgos cognitivos": "sesgos-cognitivos",
    "cognitive bias": "sesgos-cognitivos",
    "comunicación": "comunicacion",
    "communication": "comunicacion",
    "influencia": "influencia",
    "influence": "influencia",
    "ventas": "ventas",
    "sales": "ventas",
    "marketing": "marketing",
    "estrategia": "estrategia",
    "strategy": "estrategia",
    "dinero": "dinero",
    "money": "dinero",
    "riqueza": "riqueza",
    "wealth": "riqueza",
    "ahorro": "ahorro",
    "saving": "ahorro",
    "libertad financiera": "libertad-financiera",
    "financial freedom": "libertad-financiera",
}


def normalize_tag(raw: str) -> str:
    """Normalize a raw tag to its canonical form."""
    cleaned = raw.strip().lower()
    cleaned = re.sub(r"[^\w\s-]", "", cleaned)
    cleaned = re.sub(r"\s+", "-", cleaned)
    return TAG_ALIASES.get(cleaned, cleaned)


def normalize_tags(raw_tags: list[str]) -> list[str]:
    """Normalize and deduplicate a list of tags."""
    seen: set[str] = set()
    result: list[str] = []
    for tag in raw_tags:
        normalized = normalize_tag(tag)
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


# ─── Enrichment prompt ────────────────────────────────────────────────────────

SYSTEM_INSTRUCTION = """Eres un editor experto de una plataforma educativa similar a Shortform o Blinkist.
Tu especialidad es crear contenido educativo profundo, accionable y bien estructurado sobre libros de no-ficción.
Todo tu contenido está en ESPAÑOL. Siempre devuelves JSON válido, sin bloques de código markdown."""

ENRICHMENT_PROMPT_TEMPLATE = """\
Genera contenido educativo completo para el siguiente libro. TODO debe estar en ESPAÑOL.

═══════════════════════════════════════════════════════════
LIBRO: {title}
AUTOR: {author}
AÑO: {year}
CATEGORÍA: {category}
RESUMEN EXISTENTE: {summary}
INSIGHTS CONOCIDOS:
{insights_text}
═══════════════════════════════════════════════════════════

Devuelve EXACTAMENTE este objeto JSON (sin campos adicionales, sin bloques de código):

{{
  "overview": "...",
  "chapters": [
    {{"title": "...", "content": "..."}}
  ],
  "analysis": "...",
  "critiques": ["...", "...", "..."],
  "exercises": [
    {{"prompt": "...", "type": "reflection"}},
    {{"prompt": "...", "type": "action"}},
    {{"prompt": "...", "type": "reflection"}}
  ],
  "aiContext": "...",
  "tags": ["...", "..."],
  "concepts": [
    {{
      "id": "...",
      "name": "...",
      "description": "...",
      "related_tags": ["..."]
    }}
  ]
}}

ESPECIFICACIONES CAMPO POR CAMPO:

"overview" — Resumen ejecutivo de 1 página en MARKDOWN (400-600 palabras).
  Usa ## para título, ### para subsecciones, **negrita** para términos clave.
  Usa tablas markdown cuando sea útil comparar conceptos.
  Estructura recomendada: tesis central → marco principal → sección por concepto clave → conclusión accionable.

"chapters" — Array de 6 a 9 capítulos o conceptos clave del libro.
  Cada "content" es MARKDOWN de 250-350 palabras: 2-3 párrafos con **negrita** en términos importantes,
  listas cuando aplique, y al menos 1 ejemplo concreto.

"analysis" — Análisis "¿Y qué?" en MARKDOWN (300-400 palabras).
  Estructura: conexiones con otros libros similares (nombra autores y títulos específicos),
  contexto actual (cómo aplica en 2025), implicaciones para equipos/organizaciones,
  y limitaciones o contextos donde el libro NO aplica bien.

"critiques" — Exactamente 3 críticas específicas, basadas en evidencia.
  Cada crítica: 1 párrafo conciso que cuestiona una afirmación central con datos o contraargumentos.
  Evita críticas genéricas ("el libro es largo") — sé específico y académico.

"exercises" — Exactamente 3 ejercicios. Mezcla de "reflection" y "action".
  Cada prompt: instrucción clara, específica y accionable de 2-4 oraciones.
  "action" = algo que se hace en el mundo físico hoy.
  "reflection" = introspección o análisis escrito.

"aiContext" — String plano (sin markdown) de 400-600 palabras para usar como contexto del libro en Q&A con IA.
  Incluye: tesis central, marcos conceptuales numerados, conceptos clave con definiciones,
  citas importantes, aplicaciones prácticas, y conexiones con otros libros.
  Formato: secciones en MAYÚSCULAS, listas con guiones.

"tags" — Array de 8 a 15 etiquetas semánticas en español (lowercase, sin acentos, con guiones para espacios).
  Incluye: categoría del libro, conceptos principales, metodologías, conexiones con otros libros.
  Ejemplos: "sistemas", "identidad", "productividad", "habitos", "toma-de-decisiones".

"concepts" — Array de 5 a 8 conceptos clave para el grafo de conocimiento.
  Cada "id": snake_case único, específico del libro (ej: "atomic_habits_two_minute_rule").
  Cada "description": 1-2 oraciones claras que explican el concepto.
  "related_tags": 2-4 tags del array "tags" que aplican a este concepto.

IMPORTANTE: Devuelve SOLO el objeto JSON. Sin texto antes ni después. Sin ```json.
"""


def build_prompt(book: dict) -> str:
    insights_text = "\n".join(f"- {ins}" for ins in book.get("insights", []))
    return ENRICHMENT_PROMPT_TEMPLATE.format(
        title=book["title"],
        author=book["author"],
        year=book["year"],
        category=book["category"],
        summary=book.get("summary", ""),
        insights_text=insights_text or "(sin insights previos)",
    )


# ─── Schema validation ────────────────────────────────────────────────────────

REQUIRED_KEYS = {"overview", "chapters", "analysis", "critiques", "exercises", "aiContext", "tags", "concepts"}
CHAPTER_KEYS = {"title", "content"}
EXERCISE_KEYS = {"prompt", "type"}
CONCEPT_KEYS = {"id", "name", "description", "related_tags"}
VALID_EXERCISE_TYPES = {"reflection", "action"}


def validate_enrichment(data: Any, book_id: str) -> list[str]:
    """Return a list of validation errors (empty = valid)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["root is not a dict"]

    missing = REQUIRED_KEYS - set(data.keys())
    if missing:
        errors.append(f"missing keys: {missing}")

    chapters = data.get("chapters", [])
    if not isinstance(chapters, list) or len(chapters) < 4:
        errors.append(f"chapters must be a list of ≥4 items, got {len(chapters) if isinstance(chapters, list) else type(chapters)}")
    else:
        for i, ch in enumerate(chapters):
            if not isinstance(ch, dict) or not CHAPTER_KEYS.issubset(ch.keys()):
                errors.append(f"chapter[{i}] missing keys")
            elif len(ch.get("content", "")) < 100:
                errors.append(f"chapter[{i}] content too short")

    critiques = data.get("critiques", [])
    if not isinstance(critiques, list) or len(critiques) < 2:
        errors.append(f"critiques must be list of ≥2, got {critiques}")

    exercises = data.get("exercises", [])
    if not isinstance(exercises, list) or len(exercises) < 2:
        errors.append(f"exercises must be list of ≥2, got {exercises}")
    else:
        for i, ex in enumerate(exercises):
            if not isinstance(ex, dict) or not EXERCISE_KEYS.issubset(ex.keys()):
                errors.append(f"exercise[{i}] missing keys")
            elif ex.get("type") not in VALID_EXERCISE_TYPES:
                errors.append(f"exercise[{i}] invalid type '{ex.get('type')}'")

    concepts = data.get("concepts", [])
    if not isinstance(concepts, list) or len(concepts) < 3:
        errors.append(f"concepts must be list of ≥3, got {concepts}")

    for field in ("overview", "analysis", "aiContext"):
        if len(data.get(field, "")) < 100:
            errors.append(f"{field} too short")

    return errors


# ─── Single-book enrichment ───────────────────────────────────────────────────

async def enrich_book(
    book: dict,
    *,
    dry_run: bool = False,
    retries: int = 3,
    retry_delay: float = 8.0,
) -> dict:
    """Call Gemini and return enriched data dict. Raises on persistent failure."""
    book_id = book["id"]
    prompt = build_prompt(book)

    if dry_run:
        logger.info("[DRY-RUN] %s — prompt length: %d chars", book_id, len(prompt))
        return {"_dry_run": True}

    settings = get_settings()
    model = settings.content_model_name  # default: gemini-2.0-flash

    for attempt in range(1, retries + 1):
        try:
            logger.info("  → calling Gemini (%s)  attempt %d/%d", model, attempt, retries)
            data = await generate_json(
                prompt,
                system_instruction=SYSTEM_INSTRUCTION,
                model_name=model,
                temperature=0.3,
            )
            errors = validate_enrichment(data, book_id)
            if errors:
                logger.warning("  ⚠ validation errors for %s: %s", book_id, errors)
                if attempt < retries:
                    logger.info("  → retrying…")
                    await asyncio.sleep(retry_delay)
                    continue
                logger.warning("  ⚠ using result despite errors (attempt %d)", attempt)

            # Post-process tags
            data["tags"] = normalize_tags(data.get("tags", []))
            for concept in data.get("concepts", []):
                if isinstance(concept.get("related_tags"), list):
                    concept["related_tags"] = normalize_tags(concept["related_tags"])

            return data

        except Exception as exc:
            logger.warning("  ✗ error for %s (attempt %d): %s", book_id, attempt, exc)
            if attempt < retries:
                wait = retry_delay * attempt
                logger.info("  → waiting %.0fs before retry", wait)
                await asyncio.sleep(wait)
            else:
                raise

    raise RuntimeError(f"All {retries} attempts failed for {book_id}")


# ─── Checkpoint helpers ───────────────────────────────────────────────────────

def load_checkpoint() -> dict[str, Any]:
    if CHECKPOINT_PATH.exists():
        return json.loads(CHECKPOINT_PATH.read_text())
    return {}


def save_checkpoint(checkpoint: dict[str, Any]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    CHECKPOINT_PATH.write_text(json.dumps(checkpoint, ensure_ascii=False, indent=2))


# ─── TypeScript generator ─────────────────────────────────────────────────────

_TS_HEADER = """\
// AUTO-GENERATED by scripts/enrich_books.py — {date}
// Do not edit manually. Re-run the pipeline to regenerate.

import type {{ LibraryBook }} from "@/types/library";

const NO_CHAPTERS: LibraryBook["chapters"] = [];
const NO_EXERCISES: LibraryBook["exercises"] = [];

export const CURATED_BOOKS: LibraryBook[] = [
"""

_TS_FOOTER = """\
];

export const BOOK_CATEGORY_CONFIG: Record<
  string,
  { label: string; color: string; bg: string; border: string }
> = {
  productividad: { label: "Productividad", color: "text-orange-400", bg: "bg-orange-500/10", border: "border-orange-500/20" },
  habitos:       { label: "Hábitos",       color: "text-teal-400",   bg: "bg-teal-500/10",   border: "border-teal-500/20"   },
  finanzas:      { label: "Finanzas",      color: "text-emerald-400",bg: "bg-emerald-500/10",border: "border-emerald-500/20" },
  mentalidad:    { label: "Mentalidad",    color: "text-violet-400", bg: "bg-violet-500/10", border: "border-violet-500/20"  },
  negocios:      { label: "Negocios",      color: "text-sky-400",    bg: "bg-sky-500/10",    border: "border-sky-500/20"    },
  liderazgo:     { label: "Liderazgo",     color: "text-rose-400",   bg: "bg-rose-500/10",   border: "border-rose-500/20"   },
};
"""


def _ts_string(s: str) -> str:
    """Render a Python string as a TypeScript template literal."""
    # Escape backticks and ${} inside the string
    escaped = s.replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")
    return f"`{escaped}`"


def _ts_array_of_strings(items: list[str], indent: int = 4) -> str:
    ind = " " * indent
    inner = (",\n" + ind + "  ").join(_ts_string(s) for s in items)
    return f"[\n{ind}  {inner},\n{ind}]"


def _ts_chapters(chapters: list[dict], indent: int = 4) -> str:
    ind = " " * indent
    parts = []
    for ch in chapters:
        title_ts = _ts_string(ch["title"])
        content_ts = _ts_string(ch["content"])
        parts.append(f"{ind}  {{ title: {title_ts}, content: {content_ts} }}")
    return "[\n" + ",\n".join(parts) + f",\n{ind}]"


def _ts_exercises(exercises: list[dict], indent: int = 4) -> str:
    ind = " " * indent
    parts = []
    for ex in exercises:
        prompt_ts = _ts_string(ex["prompt"])
        t = ex["type"]
        parts.append(f'{ind}  {{ prompt: {prompt_ts}, type: "{t}" }}')
    return "[\n" + ",\n".join(parts) + f",\n{ind}]"


def render_book_ts(book_meta: dict, enriched: dict | None) -> str:
    """Render a single LibraryBook object as TypeScript."""
    m = book_meta
    e = enriched or {}

    has_chapters = bool(e.get("chapters"))
    has_exercises = bool(e.get("exercises"))

    overview = e.get("overview") or m.get("overview", "")
    chapters = e.get("chapters") or m.get("chapters", [])
    analysis = e.get("analysis") or m.get("analysis", "")
    critiques = e.get("critiques") or m.get("critiques", [])
    exercises = e.get("exercises") or m.get("exercises", [])
    ai_ctx = e.get("aiContext") or m.get("aiContext", "")
    tags = e.get("tags") or m.get("tags", [])

    lines: list[str] = []
    lines.append("  {")
    lines.append(f"    id: {_ts_string(m['id'])},")
    lines.append(f"    title: {_ts_string(m['title'])},")
    lines.append(f"    author: {_ts_string(m['author'])},")
    lines.append(f"    year: {m['year']},")
    lines.append(f"    category: \"{m['category']}\",")
    lines.append(f"    coverGradient: {_ts_string(m.get('coverGradient', 'from-slate-500 to-slate-700'))},")
    lines.append(f"    pages: {m.get('pages', 0)},")
    lines.append(f"    readMinutes: {m.get('readMinutes', 0)},")
    lines.append(f"    tags: {_ts_array_of_strings(tags)},")
    lines.append(f"    summary: {_ts_string(m.get('summary', ''))},")
    lines.append(f"    insights: {_ts_array_of_strings(m.get('insights', []))},")
    lines.append(f"    aiContext: {_ts_string(ai_ctx)},")
    lines.append(f"    overview: {_ts_string(overview)},")
    if has_chapters:
        lines.append(f"    chapters: {_ts_chapters(chapters)},")
    else:
        lines.append("    chapters: NO_CHAPTERS,")
    lines.append(f"    analysis: {_ts_string(analysis)},")
    lines.append(f"    critiques: {_ts_array_of_strings(critiques)},")
    if has_exercises:
        lines.append(f"    exercises: {_ts_exercises(exercises)},")
    else:
        lines.append("    exercises: NO_EXERCISES,")
    lines.append("  },")
    return "\n".join(lines)


def generate_typescript(catalog: list[dict], checkpoint: dict[str, Any]) -> str:
    header = _TS_HEADER.format(date=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"))
    book_blocks = []
    for book_meta in catalog:
        bid = book_meta["id"]
        enriched = checkpoint.get(bid, {}).get("data") if checkpoint.get(bid, {}).get("status") == "done" else None
        book_blocks.append(render_book_ts(book_meta, enriched))

    return header + "\n".join(book_blocks) + "\n" + _TS_FOOTER


# ─── Graph export ─────────────────────────────────────────────────────────────

def build_graph_import(catalog: list[dict], checkpoint: dict[str, Any]) -> dict:
    """Build the KnowledgeNode + relationship payload for Neo4j import."""
    now = datetime.now(UTC).isoformat()
    nodes: list[dict] = []
    relationships: list[dict] = []

    # Global tag → list of concept node IDs (for cross-book RELATED_TO edges)
    tag_to_concepts: dict[str, list[str]] = {}

    for book_meta in catalog:
        bid = book_meta["id"]
        entry = checkpoint.get(bid, {})
        if entry.get("status") != "done":
            continue

        data = entry.get("data", {})
        tags: list[str] = data.get("tags", [])
        concepts: list[dict] = data.get("concepts", [])

        # Book node — store full library data so frontend reads from Neo4j
        book_node_id = f"book::{bid}"
        nodes.append({
            "id": book_node_id,
            "type": "book",
            "visibility": "public",
            "book_id": bid,
            "name": book_meta["title"],
            "content": data.get("overview", book_meta.get("summary", ""))[:800],
            "source_ref": f"curated:{bid}",
            # catalog fields
            "title": book_meta["title"],
            "author": book_meta["author"],
            "year": book_meta["year"],
            "category": book_meta["category"],
            "cover_gradient": book_meta.get("coverGradient", "from-slate-500 to-slate-700"),
            "pages": book_meta.get("pages", 0),
            "read_minutes": book_meta.get("readMinutes", 0),
            "summary": book_meta.get("summary", ""),
            "insights": json.dumps(book_meta.get("insights", [])),
            # enriched fields
            "tags": json.dumps(tags),
            "overview": data.get("overview", ""),
            "chapters": json.dumps(data.get("chapters", [])),
            "analysis": data.get("analysis", ""),
            "critiques": json.dumps(data.get("critiques", [])),
            "exercises": json.dumps(data.get("exercises", [])),
            "ai_context": data.get("aiContext", ""),
            "created_at": now,
        })

        # Concept nodes
        concept_node_ids: list[str] = []
        for concept in concepts:
            cid = f"concept::{concept['id']}"
            nodes.append({
                "id": cid,
                "type": "concept",
                "visibility": "public",
                "name": concept["name"],
                "content": concept["description"],
                "source_ref": f"curated:{bid}",
                "tags": json.dumps(concept.get("related_tags", [])),
                "created_at": now,
            })
            concept_node_ids.append(cid)

            # Book CONTAINS concept
            relationships.append({
                "from": book_node_id,
                "to": cid,
                "type": "CONTAINS",
                "weight": 1.0,
            })

            # Tag index for cross-book connections
            for tag in concept.get("related_tags", []):
                tag_to_concepts.setdefault(tag, []).append(cid)

        # Book BELONGS_TO category node (domain)
        category_node_id = f"domain::{book_meta['category']}"
        relationships.append({
            "from": book_node_id,
            "to": category_node_id,
            "type": "PART_OF",
            "weight": 1.0,
        })

    # Cross-book RELATED_TO relationships via shared tags
    for tag, concept_ids in tag_to_concepts.items():
        unique_ids = list(dict.fromkeys(concept_ids))  # preserve order, dedupe
        for i in range(len(unique_ids)):
            for j in range(i + 1, len(unique_ids)):
                # Only link concepts from different books
                a, b = unique_ids[i], unique_ids[j]
                if a.split("::")[1].split("_")[0] != b.split("::")[1].split("_")[0]:
                    relationships.append({
                        "from": a,
                        "to": b,
                        "type": "RELATED_TO",
                        "weight": 0.7,
                        "shared_tag": tag,
                    })

    # Category domain nodes
    categories = {book["category"] for book in catalog}
    category_labels = {
        "productividad": "Productividad",
        "habitos": "Hábitos",
        "finanzas": "Finanzas",
        "mentalidad": "Mentalidad",
        "negocios": "Negocios",
        "liderazgo": "Liderazgo",
    }
    for cat in categories:
        nodes.append({
            "id": f"domain::{cat}",
            "type": "domain",
            "visibility": "public",
            "name": category_labels.get(cat, cat),
            "content": f"Dominio de conocimiento: {category_labels.get(cat, cat)}",
            "source_ref": "system",
            "created_at": now,
        })

    return {
        "generated_at": now,
        "node_count": len(nodes),
        "relationship_count": len(relationships),
        "nodes": nodes,
        "relationships": relationships,
    }


# ─── Neo4j push ───────────────────────────────────────────────────────────────

BATCH = 100  # nodes/relationships per round-trip


async def push_to_neo4j(graph_data: dict) -> None:
    """Write KnowledgeNodes and relationships to Neo4j using batched UNWIND."""
    from core.db import connect, disconnect, run_write

    logger.info("Connecting to Neo4j…")
    await connect()

    now = datetime.now(UTC).isoformat()
    nodes = graph_data["nodes"]
    relationships = graph_data["relationships"]

    # ── Nodes ─────────────────────────────────────────────────────────────────
    logger.info("Upserting %d nodes (batch=%d)…", len(nodes), BATCH)
    for i in range(0, len(nodes), BATCH):
        batch = nodes[i : i + BATCH]
        await run_write(
            """
            UNWIND $batch AS row
            MERGE (n:KnowledgeNode {id: row.id})
            ON CREATE SET n = row, n.created_at = $now
            ON MATCH  SET n += row, n.updated_at = $now
            """,
            {"batch": batch, "now": now},
        )
        logger.info("  nodes %d–%d ✓", i + 1, min(i + BATCH, len(nodes)))

    # ── Relationships — group by type so MERGE uses one dynamic label per call ─
    logger.info("Upserting %d relationships…", len(relationships))
    from itertools import groupby
    sorted_rels = sorted(relationships, key=lambda r: r["type"])
    for rel_type, group in groupby(sorted_rels, key=lambda r: r["type"]):
        rels = list(group)
        for i in range(0, len(rels), BATCH):
            batch = rels[i : i + BATCH]
            await run_write(
                f"""
                UNWIND $batch AS row
                MATCH (a:KnowledgeNode {{id: row.from_id}})
                WITH a, row
                MATCH (b:KnowledgeNode {{id: row.to_id}})
                MERGE (a)-[r:{rel_type}]->(b)
                ON CREATE SET r.weight = row.weight, r.created_at = $now
                ON MATCH  SET r.weight = row.weight
                """,
                {
                    "batch": [{"from_id": r["from"], "to_id": r["to"], "weight": r.get("weight", 1.0)} for r in batch],
                    "now": now,
                },
            )
        logger.info("  %s: %d ✓", rel_type, len(rels))

    await disconnect()
    logger.info("✓ Neo4j push complete")


# ─── Main pipeline ────────────────────────────────────────────────────────────

async def run(args: argparse.Namespace) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # Load catalog
    if not CATALOG_PATH.exists():
        logger.error("book_catalog.json not found at %s", CATALOG_PATH)
        sys.exit(1)
    catalog: list[dict] = json.loads(CATALOG_PATH.read_text())
    logger.info("Loaded %d books from catalog", len(catalog))

    # Load checkpoint
    checkpoint = load_checkpoint()

    # Filter books to process
    if args.book_id:
        queue = [b for b in catalog if b["id"] == args.book_id]
        if not queue:
            logger.error("Book '%s' not found in catalog", args.book_id)
            sys.exit(1)
    else:
        queue = [
            b for b in catalog
            if args.force or checkpoint.get(b["id"], {}).get("status") != "done"
        ]

    if args.limit:
        queue = queue[: args.limit]

    logger.info("%d books to process (concurrency=%d)", len(queue), args.concurrency)

    if not queue and not args.regen_output:
        logger.info("Nothing to do. Use --force to re-generate all.")
    else:
        sem = asyncio.Semaphore(args.concurrency)

        async def process_one(book: dict) -> None:
            bid = book["id"]
            async with sem:
                logger.info("[%s] Starting: %s", bid, book["title"])
                try:
                    data = await enrich_book(book, dry_run=args.dry_run)
                    if not args.dry_run:
                        checkpoint[bid] = {"status": "done", "data": data, "ts": datetime.now(UTC).isoformat()}
                        save_checkpoint(checkpoint)
                        logger.info("  ✓ [%s] done — %d chapters, %d concepts",
                                    bid, len(data.get("chapters", [])), len(data.get("concepts", [])))
                    else:
                        logger.info("  ✓ [%s] dry-run complete", bid)
                except Exception as exc:
                    checkpoint[bid] = {"status": "error", "error": str(exc), "ts": datetime.now(UTC).isoformat()}
                    save_checkpoint(checkpoint)
                    logger.error("  ✗ [%s] failed: %s", bid, exc)

        await asyncio.gather(*[process_one(b) for b in queue])

    if args.dry_run:
        logger.info("Dry-run complete — no files written")
        return

    if not queue and not args.regen_output:
        return

    # Summary
    done = sum(1 for v in checkpoint.values() if v.get("status") == "done")
    errors = sum(1 for v in checkpoint.values() if v.get("status") == "error")
    logger.info("Status: %d done, %d errors, %d total in catalog", done, errors, len(catalog))

    # Write enriched JSON
    enriched_all = {bid: v for bid, v in checkpoint.items() if v.get("status") == "done"}
    ENRICHED_JSON_PATH.write_text(json.dumps(enriched_all, ensure_ascii=False, indent=2))
    logger.info("✓ Written %s", ENRICHED_JSON_PATH)

    # Write TypeScript
    ts_content = generate_typescript(catalog, checkpoint)
    TS_OUTPUT_PATH.write_text(ts_content)
    logger.info("✓ Written %s", TS_OUTPUT_PATH)

    # Write graph import JSON
    graph_data = build_graph_import(catalog, checkpoint)
    GRAPH_PATH.write_text(json.dumps(graph_data, ensure_ascii=False, indent=2))
    logger.info("✓ Written %s — %d nodes, %d relationships",
                GRAPH_PATH, graph_data["node_count"], graph_data["relationship_count"])

    # Push to Neo4j
    if args.push_graph:
        await push_to_neo4j(graph_data)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Book Enrichment Pipeline")
    p.add_argument("--limit", type=int, default=0, help="Process only N books")
    p.add_argument("--id", dest="book_id", default="", help="Process one specific book by ID")
    p.add_argument("--concurrency", type=int, default=3, help="Parallel Gemini calls (default: 3)")
    p.add_argument("--push-graph", action="store_true", help="Write nodes/relationships to Neo4j")
    p.add_argument("--force", action="store_true", help="Re-generate already-enriched books")
    p.add_argument("--dry-run", action="store_true", help="Build prompts without calling the API")
    p.add_argument("--regen-output", action="store_true", help="Regenerate output files from checkpoint without API calls")
    return p.parse_args()


if __name__ == "__main__":
    asyncio.run(run(parse_args()))
