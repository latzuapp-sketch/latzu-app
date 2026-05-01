"""Generate a proposed workspace structure from onboarding answers.

No writes to the database — returns a pure preview JSON for the frontend
to show the user before they confirm workspace creation.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from apps.ai.services.llm import generate_json

logger = logging.getLogger(__name__)

_SYSTEM = """\
Eres un experto en organización personal y productividad. Tu tarea es analizar el perfil de un nuevo usuario de Latzu
y proponer una estructura de workspace personalizada que le sea útil desde el primer día.

Latzu es una plataforma de productividad e inteligencia personal: los usuarios pueden crear workspaces con páginas,
tomar notas, gestionar proyectos, y una IA actúa como mentor que aprende de ellos continuamente.

Reglas:
1. Propón workspaces concretos y específicos basados en las áreas activas del usuario.
2. Cada workspace tiene páginas con nombres específicos y útiles (no genéricos como "Página 1").
3. Los personality_badges deben ser breves (2-4 palabras), descriptivos y empáticos.
4. Las initial_tasks deben ser acciones concretas para el primer día, no objetivos vagos.
5. El summary debe ser una frase motivadora y personalizada, máximo 2 oraciones.
6. Responde ÚNICAMENTE con JSON válido, sin explicaciones ni texto adicional.
"""

_VISION_LABELS = {
    "base": "construir una base sólida desde cero",
    "sistematizar": "sistematizar lo que ya tiene",
    "resultado": "lograr un resultado concreto y medible",
    "transformar": "transformar completamente esta área",
    "mantener": "mantener lo actual sin que se caiga",
    "explorar": "explorar sin presión",
}


def _build_prompt(data: dict[str, Any]) -> str:
    lines: list[str] = []
    ptype = data.get("profileType", "aprendiz")
    lines.append(f"TIPO DE PERFIL: {'Estudiante universitario' if ptype == 'estudiante' else 'Aprendiz independiente'}")

    if ptype == "estudiante":
        if data.get("university"): lines.append(f"Universidad: {data['university']}")
        if data.get("career"):     lines.append(f"Carrera: {data['career']}")
        if data.get("semester"):   lines.append(f"Semestre: {data['semester']}")
        if data.get("country"):    lines.append(f"País: {data['country']}")
    else:
        if data.get("studyFocus"): lines.append(f"Área de estudio: {data['studyFocus']}")

    motivations = data.get("motivations") or []
    if motivations:
        lines.append(f"\nMOTIVACIONES ({len(motivations)}):")
        for m in motivations:
            lines.append(f"  - {m}")

    areas = data.get("activeAreas") or []
    if areas:
        lines.append(f"\nÁREAS ACTIVAS: {', '.join(areas)}")

    # Personality
    personality_parts = []
    if data.get("planningStyle"):  personality_parts.append(f"planificación: {data['planningStyle']}")
    if data.get("energyPeak"):     personality_parts.append(f"energía: {data['energyPeak']}")
    if data.get("workPace"):       personality_parts.append(f"ritmo: {data['workPace']}")
    if data.get("mainBlocker"):    personality_parts.append(f"bloqueador principal: {data['mainBlocker']}")
    if data.get("mainMotivator"):  personality_parts.append(f"motivador: {data['mainMotivator']}")
    if data.get("feedbackStyle"):  personality_parts.append(f"estilo de feedback: {data['feedbackStyle']}")
    if personality_parts:
        lines.append(f"\nPERSONALIDAD: {'; '.join(personality_parts)}")

    ai_style = data.get("aiPersonality") or []
    if ai_style:
        lines.append(f"ESTILO DE IA PREFERIDO: {', '.join(ai_style)}")

    # Vision
    vision_raw = data.get("vision90")
    if vision_raw:
        try:
            vision = json.loads(vision_raw) if isinstance(vision_raw, str) else vision_raw
            if vision:
                lines.append("\nVISIÓN 90 DÍAS:")
                for area, level in vision.items():
                    label = _VISION_LABELS.get(level, level)
                    lines.append(f"  - {area}: {label}")
        except Exception:
            pass

    profile_text = "\n".join(lines)

    return f"""{profile_text}

Genera la propuesta de workspace inicial para este usuario. Devuelve EXACTAMENTE este JSON:
{{
  "personality_badges": ["badge1", "badge2", "badge3"],
  "workspaces": [
    {{
      "title": "Nombre del workspace",
      "icon": "emoji",
      "description": "Una línea sobre el propósito de este espacio",
      "pages": [
        {{"title": "Nombre página", "description": "qué contiene esta página", "icon": "emoji"}},
        ...
      ]
    }},
    ...
  ],
  "initial_tasks": [
    {{"title": "Acción concreta para hoy o esta semana", "area": "nombre del área"}},
    ...
  ],
  "summary": "Frase motivadora personalizada en 1-2 oraciones."
}}

Reglas para workspaces:
- Crea exactamente un workspace por área activa del usuario (máximo 6).
- Cada workspace tiene entre 3 y 6 páginas específicas y útiles.
- Los nombres de páginas deben ser específicos (ej: "Plan de 90 días", "Recursos clave", "Avance semanal").
- Personality badges: exactamente 3 badges de 2-4 palabras que capturen quién es este usuario.
- Initial tasks: 4-5 acciones concretas y realizables en los próximos 7 días.
"""


async def generate_preview(user_id: str, data: dict[str, Any]) -> dict[str, Any]:
    prompt = _build_prompt(data)
    try:
        result = await generate_json(prompt, system_instruction=_SYSTEM, temperature=0.4)
        return result
    except Exception as exc:
        logger.error("Preview generation failed for user %s: %s", user_id, exc)
        # Return a minimal fallback so the frontend doesn't break
        areas = data.get("activeAreas") or ["General"]
        return {
            "personality_badges": ["Aprendiz activo", "En construcción", "Orientado a metas"],
            "workspaces": [
                {
                    "title": area,
                    "icon": "📁",
                    "description": f"Tu espacio para {area.lower()}",
                    "pages": [
                        {"title": "Mis objetivos", "description": "Qué quieres lograr aquí", "icon": "🎯"},
                        {"title": "Recursos clave", "description": "Links, notas y materiales", "icon": "📚"},
                        {"title": "Avance semanal", "description": "Seguimiento de progreso", "icon": "📊"},
                    ],
                }
                for area in areas[:4]
            ],
            "initial_tasks": [
                {"title": f"Definir tu objetivo principal en {areas[0]}", "area": areas[0]},
                {"title": "Explorar las secciones de Latzu", "area": "General"},
            ],
            "summary": "Tu espacio está listo para crecer contigo. Empieza por lo que más te importa hoy.",
        }
