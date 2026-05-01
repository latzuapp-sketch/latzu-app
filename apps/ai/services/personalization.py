"""AI-driven user personalization.

Called once after onboarding. Analyzes the user's profile and creates an
initial workspace structure + knowledge graph nodes so they land on a
pre-organized dashboard instead of an empty one.
"""

import logging
from typing import Any

from apps.ai.services.agent_tools import ToolExecutor
from apps.ai.services.llm import agent_chat_turn

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """\
Eres un asistente experto en organización académica y del aprendizaje personal.
Tu única tarea es crear el espacio de aprendizaje inicial de un nuevo usuario en la plataforma Latzu.

REGLAS:
1. Usa SOLO las herramientas disponibles. No escribas texto explicativo.
2. Para ESTUDIANTES UNIVERSITARIOS:
   - Crea un workspace "📚 Materias" y añade una página por cada materia típica de su carrera y semestre.
     Si no conoces las materias exactas, dedúcelas del nombre de la carrera (sé específico, no genérico).
   - Crea un workspace "📝 Notas" vacío (sin páginas).
3. Para APRENDICES INDEPENDIENTES:
   - Crea un workspace basado en su área/tema de estudio o intereses principales.
   - Crea un workspace "📝 Notas" vacío.
4. Para TODOS los usuarios:
   - Si declararon metas, crea un workspace "🎯 Mis Metas" con una página por cada meta.
   - Crea 3-5 nodos de conocimiento (create_knowledge_node) con información clave sobre sus temas principales.
5. Sé específico y útil — workspaces y páginas con nombres reales, no genéricos.
"""


def _build_profile_text(data: dict[str, Any]) -> str:
    lines: list[str] = []
    ptype = data.get("profileType", "aprendiz")

    if ptype == "estudiante":
        lines.append("Tipo: Estudiante universitario")
        if data.get("university"):
            lines.append(f"Universidad: {data['university']}")
        if data.get("career"):
            lines.append(f"Carrera: {data['career']}")
        if data.get("semester"):
            lines.append(f"Semestre: {data['semester']}")
        if data.get("country"):
            lines.append(f"País: {data['country']}")
    else:
        lines.append("Tipo: Aprendiz independiente")
        if data.get("studyFocus"):
            lines.append(f"Área de estudio: {data['studyFocus']}")
        if data.get("country"):
            lines.append(f"País: {data['country']}")

    if data.get("experience"):
        lines.append(f"Nivel: {data['experience']}")
    if data.get("learningStyle"):
        lines.append(f"Estilo de aprendizaje: {data['learningStyle']}")

    interests = data.get("interests") or []
    if interests:
        lines.append(f"Intereses: {', '.join(interests)}")

    goals = data.get("goals") or []
    if goals:
        lines.append(f"Metas ({len(goals)}):")
        for g in goals:
            lines.append(f"  - {g}")

    return "\n".join(lines)


async def personalize_user(
    user_id: str,
    onboarding_data: dict[str, Any],
) -> dict[str, Any]:
    """Create the initial workspace structure and knowledge nodes for a new user."""
    executor = ToolExecutor(user_id=user_id)
    profile_text = _build_profile_text(onboarding_data)

    prompt = (
        f"Nuevo usuario registrado. Crea su espacio de aprendizaje inicial.\n\n"
        f"PERFIL:\n{profile_text}\n\n"
        "Crea los workspaces, páginas y nodos de conocimiento apropiados ahora."
    )

    try:
        _reply, actions = await agent_chat_turn(
            history=[],
            user_message=prompt,
            tool_executor=executor,
            system_instruction=_SYSTEM_PROMPT,
            temperature=0.3,
            max_tool_calls=25,
        )
    except Exception as exc:
        logger.error("Personalization failed for user %s: %s", user_id, exc)
        return {
            "workspaces_created": 0,
            "pages_created": 0,
            "knowledge_nodes_created": 0,
            "message": "Setup parcial — puedes crear espacios manualmente.",
        }

    ws_count   = sum(1 for a in actions if a.tool_name == "create_workspace"      and a.status == "success")
    page_count = sum(1 for a in actions if a.tool_name == "create_workspace_page" and a.status == "success")
    node_count = sum(1 for a in actions if a.tool_name == "create_knowledge_node" and a.status == "success")

    logger.info(
        "Personalization complete for user %s: %d workspaces, %d pages, %d nodes",
        user_id, ws_count, page_count, node_count,
    )

    return {
        "workspaces_created": ws_count,
        "pages_created": page_count,
        "knowledge_nodes_created": node_count,
        "message": f"Creados {ws_count} espacios de trabajo con {page_count} páginas.",
    }
