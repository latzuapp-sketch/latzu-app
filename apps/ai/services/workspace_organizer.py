"""Workspace auto-organization agent.

Two modes:
  generate_suggestions(user_id) → list of proposed changes with rationale
  execute_instruction(user_id, instruction) → apply a free-text command
  apply_suggestion(user_id, suggestion_id, data) → apply one specific suggestion
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from core.db import run_query, run_write
from apps.ai.services.llm import generate_json

logger = logging.getLogger(__name__)

_SYSTEM = """\
Eres un agente de organización de workspaces inteligente para la plataforma Latzu.
Analizas el contenido existente del usuario y produces sugerencias estructuradas o ejecutas instrucciones.

IMPORTANTE:
- Devuelve ÚNICAMENTE JSON válido, sin texto explicativo.
- Sé específico en las acciones: nombra los workspaces y páginas concretos afectados.
- No sugiereas cambios triviales o innecesarios.
- Prioriza organización por áreas de vida o temas coherentes.
"""


async def _fetch_workspace_snapshot(user_id: str) -> str:
    """Returns a text summary of the user's current workspaces + pages."""
    rows = await run_query(
        """
        MATCH (e:EntityInstance {user_id: $uid, entity_type: 'Workspace'})
        OPTIONAL MATCH (e)-[:CONTAINS]->(p:EntityInstance {entity_type: 'Page'})
        RETURN e.id AS ws_id, e.properties AS ws_props,
               collect({id: p.id, props: p.properties}) AS pages
        ORDER BY e.created_at DESC
        LIMIT 50
        """,
        {"uid": user_id},
    )
    if not rows:
        return "El usuario no tiene workspaces todavía."

    lines: list[str] = []
    for row in rows:
        try:
            wp = json.loads(row["ws_props"]) if isinstance(row["ws_props"], str) else (row["ws_props"] or {})
        except Exception:
            wp = {}
        ws_title = wp.get("title", "Sin título")
        ws_id = row["ws_id"]
        lines.append(f"Workspace: '{ws_title}' (id:{ws_id})")
        pages = row.get("pages") or []
        for pg in pages:
            if not pg or not pg.get("id"):
                continue
            try:
                pp = json.loads(pg["props"]) if isinstance(pg["props"], str) else (pg["props"] or {})
            except Exception:
                pp = {}
            pg_title = pp.get("title", "Sin título")
            lines.append(f"  └── Página: '{pg_title}' (id:{pg['id']})")

    return "\n".join(lines) if lines else "Sin workspaces."


async def generate_suggestions(user_id: str) -> list[dict[str, Any]]:
    """Analyze the user's workspace and return a list of organization suggestions."""
    snapshot = await _fetch_workspace_snapshot(user_id)

    prompt = f"""Estado actual del workspace del usuario:

{snapshot}

Analiza este workspace y genera sugerencias de organización concretas y útiles.
Devuelve EXACTAMENTE este JSON:
{{
  "suggestions": [
    {{
      "id": "uuid-string",
      "type": "merge|move|create|rename|archive",
      "title": "Título corto de la sugerencia",
      "description": "Descripción clara de qué hacer y por qué",
      "affected_ids": ["id1", "id2"]
    }},
    ...
  ]
}}

Tipos de sugerencia:
- merge: fusionar dos workspaces/páginas similares
- move: mover páginas a un workspace más apropiado
- create: crear workspace o página que falta y sería útil
- rename: renombrar para mayor claridad
- archive: archivar contenido obsoleto o inactivo

Genera entre 2 y 6 sugerencias concretas. Si el workspace está bien organizado, genera menos.
Si no hay workspaces, sugiere crear los primeros basados en áreas de vida comunes.
"""

    try:
        result = await generate_json(prompt, system_instruction=_SYSTEM, temperature=0.3)
        suggestions = result.get("suggestions", [])
        # Ensure each suggestion has an id
        for s in suggestions:
            if not s.get("id"):
                s["id"] = str(uuid.uuid4())
        return suggestions
    except Exception as exc:
        logger.error("Workspace suggestions failed for user %s: %s", user_id, exc)
        return []


async def execute_instruction(user_id: str, instruction: str) -> dict[str, Any]:
    """Execute a natural-language workspace organization instruction."""
    snapshot = await _fetch_workspace_snapshot(user_id)

    prompt = f"""Estado actual del workspace del usuario:

{snapshot}

INSTRUCCIÓN DEL USUARIO: "{instruction}"

Analiza el workspace y la instrucción. Devuelve EXACTAMENTE este JSON:
{{
  "plan": [
    {{
      "action": "create_workspace|rename_workspace|create_page|move_page|archive_workspace|archive_page",
      "target_id": "id del elemento afectado (null si es creación)",
      "new_title": "nuevo título si aplica (null si no)",
      "parent_id": "id del workspace padre si es página (null si no aplica)",
      "description": "qué hace esta acción exactamente"
    }},
    ...
  ],
  "summary": "Resumen de lo que se va a hacer en 1-2 oraciones."
}}

Solo incluye acciones que el usuario pidió explícitamente. No hagas cambios no solicitados.
Si la instrucción no es clara, devuelve un plan vacío con un summary explicando qué se necesita.
"""

    try:
        result = await generate_json(prompt, system_instruction=_SYSTEM, temperature=0.2)
        plan = result.get("plan", [])
        summary = result.get("summary", "")
        actions_taken: list[str] = []

        for action in plan:
            action_type = action.get("action", "")
            target_id = action.get("target_id")
            new_title = action.get("new_title")
            parent_id = action.get("parent_id")
            description = action.get("description", "")

            try:
                if action_type == "create_workspace":
                    eid = str(uuid.uuid4())
                    props = json.dumps({"title": new_title or "Nuevo workspace", "icon": "📁", "description": "", "userId": user_id})
                    await run_write(
                        """
                        CREATE (e:EntityInstance {
                            id: $id, entity_type: 'Workspace', user_id: $uid,
                            properties: $props, created_at: datetime(), updated_at: datetime()
                        })
                        """,
                        {"id": eid, "uid": user_id, "props": props},
                    )
                    actions_taken.append(f"✓ {description or f'Workspace creado: {new_title}'}")

                elif action_type == "rename_workspace" and target_id and new_title:
                    rows = await run_query(
                        "MATCH (e:EntityInstance {id: $id, user_id: $uid}) RETURN e.properties AS props",
                        {"id": target_id, "uid": user_id},
                    )
                    if rows:
                        try:
                            props = json.loads(rows[0]["props"]) if isinstance(rows[0]["props"], str) else (rows[0]["props"] or {})
                        except Exception:
                            props = {}
                        props["title"] = new_title
                        await run_write(
                            "MATCH (e:EntityInstance {id: $id, user_id: $uid}) SET e.properties = $props",
                            {"id": target_id, "uid": user_id, "props": json.dumps(props)},
                        )
                        actions_taken.append(f"✓ {description or f'Renombrado a: {new_title}'}")

                elif action_type == "create_page" and parent_id and new_title:
                    eid = str(uuid.uuid4())
                    props = json.dumps({"title": new_title, "content": "", "userId": user_id})
                    await run_write(
                        """
                        MATCH (ws:EntityInstance {id: $parent_id, user_id: $uid})
                        CREATE (p:EntityInstance {
                            id: $id, entity_type: 'Page', user_id: $uid,
                            properties: $props, created_at: datetime(), updated_at: datetime()
                        })
                        CREATE (ws)-[:CONTAINS]->(p)
                        """,
                        {"id": eid, "parent_id": parent_id, "uid": user_id, "props": props},
                    )
                    actions_taken.append(f"✓ {description or f'Página creada: {new_title}'}")

                else:
                    actions_taken.append(f"⊘ Acción '{action_type}' no ejecutada: {description}")

            except Exception as exc:
                logger.error("Workspace action %s failed: %s", action_type, exc)
                actions_taken.append(f"✗ Error en: {description}")

        return {
            "success": True,
            "actions_taken": actions_taken,
            "message": summary,
        }

    except Exception as exc:
        logger.error("Workspace instruction failed for user %s: %s", user_id, exc)
        return {
            "success": False,
            "actions_taken": [],
            "message": "No pude procesar la instrucción. Intenta de nuevo.",
        }


async def apply_suggestion(user_id: str, suggestion_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """Apply a previously generated suggestion."""
    suggestion_type = data.get("type", "")
    affected_ids = data.get("affected_ids", [])
    description = data.get("description", "")

    try:
        if suggestion_type == "create":
            title = data.get("title", "Nuevo espacio")
            eid = str(uuid.uuid4())
            props = json.dumps({"title": title, "icon": "📁", "description": description, "userId": user_id})
            await run_write(
                """
                CREATE (e:EntityInstance {
                    id: $id, entity_type: 'Workspace', user_id: $uid,
                    properties: $props, created_at: datetime(), updated_at: datetime()
                })
                """,
                {"id": eid, "uid": user_id, "props": props},
            )
            return {"success": True, "actions_taken": [f"✓ Creado: {title}"], "message": "Workspace creado."}

        elif suggestion_type == "rename" and affected_ids:
            new_name = data.get("new_name") or data.get("title", "")
            if new_name:
                rows = await run_query(
                    "MATCH (e:EntityInstance {id: $id, user_id: $uid}) RETURN e.properties AS props",
                    {"id": affected_ids[0], "uid": user_id},
                )
                if rows:
                    try:
                        props = json.loads(rows[0]["props"]) if isinstance(rows[0]["props"], str) else (rows[0]["props"] or {})
                    except Exception:
                        props = {}
                    props["title"] = new_name
                    await run_write(
                        "MATCH (e:EntityInstance {id: $id, user_id: $uid}) SET e.properties = $props",
                        {"id": affected_ids[0], "uid": user_id, "props": json.dumps(props)},
                    )
                    return {"success": True, "actions_taken": [f"✓ Renombrado a: {new_name}"], "message": "Renombrado correctamente."}

        return {"success": False, "actions_taken": [], "message": f"No se pudo aplicar sugerencia de tipo '{suggestion_type}'."}

    except Exception as exc:
        logger.error("Apply suggestion %s failed for user %s: %s", suggestion_id, user_id, exc)
        return {"success": False, "actions_taken": [], "message": "Error al aplicar la sugerencia."}
