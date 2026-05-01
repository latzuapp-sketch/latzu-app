"""
Latzu Seed Script
=================
Populates both backends with a realistic demo dataset so you can see the
full system working end-to-end.

What it creates
---------------
Entity API (port 8000)
  • 4 EntityType schemas  : Persona, Concepto, Libro, Organizacion
  • 12 EntityInstance records spread across those types

AI Service (port 8001)
  • 4 text extractions that seed the knowledge graph with nodes + relationships
    (requires GEMINI_API_KEY in .env — skipped gracefully if not configured)

Usage
-----
    # Both backends must be running first:
    #   poetry run uvicorn apps.api.main:app --reload --port 8000
    #   poetry run uvicorn apps.ai.main:app  --reload --port 8001

    poetry run python scripts/seed.py

    # Target a different host (e.g. staging):
    API_URL=http://staging:8000 AI_URL=http://staging:8001 poetry run python scripts/seed.py
"""

import json
import os
import sys
import textwrap
from typing import Any

import httpx

# ─── Config ───────────────────────────────────────────────────────────────────

API_URL = os.getenv("API_URL", "http://localhost:8000") + "/graphql"
AI_URL  = os.getenv("AI_URL",  "http://localhost:8000") + "/graphql"
TIMEOUT = 60  # seconds — text extraction can be slow

# ─── GraphQL helpers ──────────────────────────────────────────────────────────

def gql(client: httpx.Client, url: str, query: str, variables: dict | None = None) -> dict:
    resp = client.post(url, json={"query": query, "variables": variables or {}}, timeout=TIMEOUT)
    resp.raise_for_status()
    body = resp.json()
    if "errors" in body:
        msgs = [e.get("message", str(e)) for e in body["errors"]]
        raise RuntimeError("GraphQL errors: " + " | ".join(msgs))
    return body["data"]


# ─── Pretty printing ──────────────────────────────────────────────────────────

RESET  = "\033[0m"
BOLD   = "\033[1m"
GREEN  = "\033[32m"
YELLOW = "\033[33m"
CYAN   = "\033[36m"
RED    = "\033[31m"
DIM    = "\033[2m"


def header(title: str) -> None:
    bar = "─" * (len(title) + 4)
    print(f"\n{BOLD}{CYAN}┌{bar}┐")
    print(f"│  {title}  │")
    print(f"└{bar}┘{RESET}")


def ok(msg: str) -> None:
    print(f"  {GREEN}✓{RESET} {msg}")


def skip(msg: str) -> None:
    print(f"  {YELLOW}↷{RESET} {msg}")


def fail(msg: str) -> None:
    print(f"  {RED}✗{RESET} {msg}")


def info(msg: str) -> None:
    print(f"  {DIM}{msg}{RESET}")


# ─── Seed data ────────────────────────────────────────────────────────────────

ENTITY_TYPES = [
    {
        "name": "Leccion",
        "description": "Una lección interactiva disponible en la plataforma Latzu",
        "properties": [
            {"name": "lessonId",    "type": "string", "required": True,  "description": "ID único usado en la URL (/learn/[lessonId])"},
            {"name": "titulo",      "type": "string", "required": True,  "description": "Título de la lección"},
            {"name": "descripcion", "type": "string", "required": False, "description": "Descripción breve"},
            {"name": "minutos",     "type": "int",    "required": False, "description": "Duración estimada en minutos"},
            {"name": "dificultad",  "type": "string", "required": False, "description": "beginner | intermediate | advanced"},
            {"name": "ruta",        "type": "string", "required": False, "description": "ID de la ruta de aprendizaje"},
        ],
    },
    {
        "name": "Persona",
        "description": "Una persona relevante en el mundo de la tecnología y la ciencia",
        "properties": [
            {"name": "nombre",       "type": "string",  "required": True,  "description": "Nombre completo"},
            {"name": "rol",          "type": "string",  "required": False, "description": "Rol o profesión principal"},
            {"name": "organizacion", "type": "string",  "required": False, "description": "Organización a la que pertenece"},
            {"name": "nacimiento",   "type": "int",     "required": False, "description": "Año de nacimiento"},
            {"name": "activa",       "type": "bool",    "required": False, "description": "Si la persona está activa actualmente"},
        ],
    },
    {
        "name": "Concepto",
        "description": "Un concepto técnico o científico dentro del dominio de IA y tecnología",
        "properties": [
            {"name": "nombre",      "type": "string", "required": True,  "description": "Nombre del concepto"},
            {"name": "dominio",     "type": "string", "required": False, "description": "Área de conocimiento (IA, bases de datos, etc.)"},
            {"name": "descripcion", "type": "string", "required": False, "description": "Explicación breve"},
            {"name": "nivel",       "type": "string", "required": False, "description": "Básico | Intermedio | Avanzado"},
        ],
    },
    {
        "name": "Libro",
        "description": "Un libro de referencia en ingeniería de software o ciencias de la computación",
        "properties": [
            {"name": "titulo",  "type": "string", "required": True,  "description": "Título del libro"},
            {"name": "autor",   "type": "string", "required": False, "description": "Autor(es)"},
            {"name": "anio",    "type": "int",    "required": False, "description": "Año de publicación"},
            {"name": "isbn",    "type": "string", "required": False, "description": "ISBN-13"},
            {"name": "puntuacion", "type": "float", "required": False, "description": "Puntuación del 0 al 10"},
        ],
    },
    {
        "name": "Organizacion",
        "description": "Empresa, instituto o grupo de investigación del sector tecnológico",
        "properties": [
            {"name": "nombre",   "type": "string", "required": True,  "description": "Nombre de la organización"},
            {"name": "tipo",     "type": "string", "required": False, "description": "Empresa | Instituto | ONG | Startup"},
            {"name": "pais",     "type": "string", "required": False, "description": "País de origen"},
            {"name": "fundacion","type": "int",    "required": False, "description": "Año de fundación"},
            {"name": "url",      "type": "string", "required": False, "description": "Sitio web"},
        ],
    },
    {
        "name": "InteractiveLesson",
        "description": "Lección interactiva con bloques de contenido, quizzes, ejercicios e IA",
        "properties": [
            {"name": "lessonId",         "type": "string", "required": True,  "description": "ID de URL (ej. intro-ai)"},
            {"name": "title",            "type": "string", "required": True,  "description": "Título de la lección"},
            {"name": "description",      "type": "string", "required": False, "description": "Descripción breve"},
            {"name": "estimatedMinutes", "type": "number", "required": False, "description": "Duración estimada en minutos"},
            {"name": "difficulty",       "type": "string", "required": False, "description": "beginner | intermediate | advanced"},
            {"name": "tags",             "type": "json",   "required": False, "description": "Array de tags"},
            {"name": "concepts",         "type": "json",   "required": False, "description": "Array de concept IDs"},
            {"name": "prerequisites",    "type": "json",   "required": False, "description": "Array de lesson IDs previos"},
            {"name": "blocks",           "type": "json",   "required": True,  "description": "Array de LessonBlock (content/quiz/exercise/ai-interaction/reflection)"},
        ],
    },
    {
        "name": "WorkspacePage",
        "description": "Página dentro de un workspace: puede ser página, nota, PDF, podcast o vídeo",
        "properties": [
            {"name": "workspaceId", "type": "string", "required": True,  "description": "ID del workspace padre"},
            {"name": "parentId",    "type": "string", "required": False, "description": "ID de la página padre (null = top-level)"},
            {"name": "title",       "type": "string", "required": True,  "description": "Título de la página"},
            {"name": "icon",        "type": "string", "required": False, "description": "Emoji o icono"},
            {"name": "pageType",    "type": "string", "required": True,  "description": "page | note | pdf | podcast | video"},
            {"name": "content",     "type": "string", "required": False, "description": "Contenido serializado (Block[] JSON)"},
            {"name": "mediaUrl",    "type": "string", "required": False, "description": "URL del archivo para pdf/podcast/video"},
            {"name": "order",       "type": "float",  "required": False, "description": "Orden dentro del workspace (float, Date.now() on create)"},
            {"name": "userId",      "type": "string", "required": True,  "description": "ID del usuario propietario"},
        ],
    },
    {
        "name": "Workspace",
        "description": "Espacio de trabajo personal del usuario para organizar páginas y notas",
        "properties": [
            {"name": "title",       "type": "string", "required": True,  "description": "Nombre del workspace"},
            {"name": "description", "type": "string", "required": False, "description": "Descripción breve"},
            {"name": "icon",        "type": "string", "required": False, "description": "Emoji o icono representativo"},
            {"name": "userId",      "type": "string", "required": True,  "description": "ID del usuario propietario"},
        ],
    },
    {
        "name": "LearningPath",
        "description": "Ruta de aprendizaje: secuencia ordenada de lecciones con objetivos",
        "properties": [
            {"name": "pathId",         "type": "string", "required": True,  "description": "ID único de la ruta"},
            {"name": "title",          "type": "string", "required": True,  "description": "Título"},
            {"name": "description",    "type": "string", "required": False, "description": "Descripción"},
            {"name": "lessons",        "type": "json",   "required": True,  "description": "Array ordenado de lesson IDs"},
            {"name": "estimatedHours", "type": "number", "required": False, "description": "Horas totales estimadas"},
            {"name": "difficulty",     "type": "string", "required": False, "description": "beginner | intermediate | advanced"},
            {"name": "tags",           "type": "json",   "required": False, "description": "Array de tags"},
            {"name": "outcomes",       "type": "json",   "required": False, "description": "Objetivos de aprendizaje"},
        ],
    },
]


ENTITY_INSTANCES = [
    # ── Lecciones ──
    {
        "entityType": "Leccion",
        "properties": {"lessonId": "intro-ai", "titulo": "Introducción a la Inteligencia Artificial",
                       "descripcion": "Aprende los conceptos fundamentales de la IA y cómo está transformando el mundo",
                       "minutos": 15, "dificultad": "beginner", "ruta": "ai-fundamentals"},
    },
    {
        "entityType": "Leccion",
        "properties": {"lessonId": "ml-basics", "titulo": "Machine Learning: De los Datos al Modelo",
                       "descripcion": "Comprende el ciclo completo de un proyecto de ML y los algoritmos más importantes",
                       "minutos": 25, "dificultad": "beginner", "ruta": "ai-fundamentals"},
    },
    {
        "entityType": "Leccion",
        "properties": {"lessonId": "knowledge-graphs", "titulo": "Grafos de Conocimiento y Neo4j",
                       "descripcion": "Aprende cómo las bases de datos de grafos organizan el conocimiento",
                       "minutos": 20, "dificultad": "intermediate", "ruta": "ai-knowledge-systems"},
    },
    {
        "entityType": "Leccion",
        "properties": {"lessonId": "rag-sistemas", "titulo": "RAG: Conectando IA con tu Conocimiento",
                       "descripcion": "Descubre cómo Latzu usa RAG para que el chat responda con tus propios datos",
                       "minutos": 20, "dificultad": "intermediate", "ruta": "ai-knowledge-systems"},
    },
    # ── Personas ──
    {
        "entityType": "Persona",
        "properties": {"nombre": "Alan Turing", "rol": "Matemático y científico de la computación",
                       "organizacion": "University of Manchester", "nacimiento": 1912, "activa": False},
    },
    {
        "entityType": "Persona",
        "properties": {"nombre": "Grace Hopper", "rol": "Almirante y pionera en programación",
                       "organizacion": "US Navy", "nacimiento": 1906, "activa": False},
    },
    {
        "entityType": "Persona",
        "properties": {"nombre": "Geoffrey Hinton", "rol": "Investigador en aprendizaje profundo",
                       "organizacion": "University of Toronto", "nacimiento": 1947, "activa": True},
    },
    {
        "entityType": "Persona",
        "properties": {"nombre": "Yann LeCun", "rol": "Director de Investigación en IA",
                       "organizacion": "Meta AI", "nacimiento": 1960, "activa": True},
    },
    # ── Conceptos ──
    {
        "entityType": "Concepto",
        "properties": {"nombre": "Aprendizaje Automático", "dominio": "Inteligencia Artificial",
                       "descripcion": "Rama de la IA que permite a los sistemas aprender de datos sin ser programados explícitamente",
                       "nivel": "Básico"},
    },
    {
        "entityType": "Concepto",
        "properties": {"nombre": "Grafo de Conocimiento", "dominio": "Bases de Datos",
                       "descripcion": "Red semántica que representa entidades y sus relaciones para razonamiento estructurado",
                       "nivel": "Intermedio"},
    },
    {
        "entityType": "Concepto",
        "properties": {"nombre": "Retrieval-Augmented Generation", "dominio": "Inteligencia Artificial",
                       "descripcion": "Técnica que combina recuperación de información con generación de texto para respuestas fundamentadas",
                       "nivel": "Avanzado"},
    },
    # ── Libros ──
    {
        "entityType": "Libro",
        "properties": {"titulo": "Clean Code", "autor": "Robert C. Martin",
                       "anio": 2008, "isbn": "978-0132350884", "puntuacion": 9.1},
    },
    {
        "entityType": "Libro",
        "properties": {"titulo": "Designing Data-Intensive Applications", "autor": "Martin Kleppmann",
                       "anio": 2017, "isbn": "978-1449373320", "puntuacion": 9.7},
    },
    {
        "entityType": "Libro",
        "properties": {"titulo": "The Pragmatic Programmer", "autor": "David Thomas, Andrew Hunt",
                       "anio": 2019, "isbn": "978-0135957059", "puntuacion": 9.3},
    },
    # ── Organizaciones ──
    {
        "entityType": "Organizacion",
        "properties": {"nombre": "Google DeepMind", "tipo": "Empresa",
                       "pais": "Reino Unido", "fundacion": 2010, "url": "https://deepmind.google"},
    },
    {
        "entityType": "Organizacion",
        "properties": {"nombre": "Neo4j Inc.", "tipo": "Empresa",
                       "pais": "Estados Unidos", "fundacion": 2007, "url": "https://neo4j.com"},
    },
]


# ─── Interactive Lessons ─────────────────────────────────────────────────────

LESSONS_DATA = [
    {
        "entityType": "InteractiveLesson",
        "properties": {
            "lessonId": "intro-ai",
            "title": "Introducción a la Inteligencia Artificial",
            "description": "Aprende los conceptos fundamentales de la IA y cómo está transformando el mundo",
            "estimatedMinutes": 15,
            "difficulty": "beginner",
            "tags": ["IA", "Fundamentos"],
            "concepts": ["machine-learning", "neural-networks"],
            "prerequisites": [],
            "blocks": [
                {
                    "type": "content",
                    "markdown": (
                        "# ¿Qué es la Inteligencia Artificial?\n\n"
                        "La **Inteligencia Artificial (IA)** es un campo de la informática que se enfoca en crear "
                        "sistemas capaces de realizar tareas que normalmente requieren inteligencia humana.\n\n"
                        "## Tipos principales de IA\n\n"
                        "1. **IA Estrecha (Narrow AI)**: Diseñada para tareas específicas — como reconocer imágenes o traducir texto\n"
                        "2. **IA General (AGI)**: Capacidad cognitiva similar a la humana — todavía teórica\n"
                        "3. **Superinteligencia**: Supera la inteligencia humana en todos los aspectos — futuro especulativo\n\n"
                        "## Historia rápida\n\n"
                        '- **1950** — Alan Turing propone el *Test de Turing* para evaluar si una máquina puede "pensar"\n'
                        '- **1956** — Se acuña el término "Inteligencia Artificial" en Dartmouth\n'
                        "- **2012** — Deep learning revoluciona el reconocimiento de imágenes\n"
                        "- **2022** — ChatGPT democratiza los modelos de lenguaje para el público general\n\n"
                        "> La IA ya está presente en tu vida diaria: desde asistentes virtuales hasta recomendaciones de contenido."
                    ),
                },
                {
                    "type": "quiz",
                    "question": "¿Cuál de los siguientes es un ejemplo de IA Estrecha?",
                    "options": [
                        "Un robot que puede hacer cualquier tarea humana",
                        "Un asistente virtual como Siri o Alexa",
                        "Un sistema que supera la inteligencia humana en todo",
                        "Una IA con conciencia propia",
                    ],
                    "correctIndex": 1,
                    "explanation": (
                        "Los asistentes virtuales como Siri o Alexa son ejemplos de IA Estrecha: están diseñados "
                        "para tareas específicas (reconocer voz, responder preguntas) pero no pueden generalizar "
                        "fuera de ese dominio."
                    ),
                    "points": 10,
                },
                {
                    "type": "content",
                    "markdown": (
                        "## Machine Learning — el motor de la IA moderna\n\n"
                        "El **Machine Learning** (Aprendizaje Automático) es la rama de la IA que permite a los "
                        "sistemas **aprender de datos** sin ser programados explícitamente para cada caso.\n\n"
                        "### Los tres paradigmas de aprendizaje\n\n"
                        "| Tipo | Cómo aprende | Ejemplo |\n"
                        "|------|-------------|--------|\n"
                        "| **Supervisado** | De datos etiquetados (input → output conocido) | Detector de spam |\n"
                        "| **No supervisado** | Encuentra patrones en datos sin etiquetar | Segmentación de clientes |\n"
                        "| **Por refuerzo** | Maximiza recompensas mediante prueba y error | Juegos de IA (AlphaGo) |\n\n"
                        "### Ciclo de un modelo de ML\n\n"
                        "1. **Recopilar datos** → 2. **Entrenar modelo** → 3. **Evaluar** → 4. **Desplegar** → 5. **Monitorizar**"
                    ),
                },
                {
                    "type": "exercise",
                    "prompt": (
                        "Identifica 3 aplicaciones de IA que uses en tu vida cotidiana. Para cada una, indica: "
                        "(1) qué tipo de IA es, (2) qué datos usa para aprender, y (3) qué tarea resuelve."
                    ),
                    "hints": [
                        "Piensa en tu smartphone: reconocimiento facial, teclado predictivo, mapas…",
                        "Considera plataformas de streaming: ¿cómo saben qué recomendarte?",
                        "Los filtros de correo spam son uno de los ejemplos más clásicos de ML supervisado",
                    ],
                },
                {
                    "type": "ai-interaction",
                    "context": (
                        "El estudiante está aprendiendo sobre IA y Machine Learning por primera vez. "
                        "Ayúdale a explorar los conceptos con ejemplos concretos de su área de interés."
                    ),
                    "suggestedQuestions": [
                        "¿Cómo funciona exactamente el aprendizaje supervisado con un ejemplo real?",
                        "¿Cuáles son las aplicaciones de IA con más impacto en los próximos años?",
                        "¿Necesito saber programar para trabajar en IA o hay roles no técnicos?",
                    ],
                },
                {
                    "type": "reflection",
                    "prompt": "Reflexiona sobre cómo la IA podría impactar tu campo profesional o área de estudio en los próximos 5 años.",
                    "guidingQuestions": [
                        "¿Qué tareas repetitivas de tu trabajo podrían automatizarse?",
                        "¿Qué nuevas habilidades serán más valiosas en un mundo con IA?",
                        "¿Ves la IA principalmente como una herramienta, una amenaza o una oportunidad?",
                    ],
                },
                {
                    "type": "quiz",
                    "question": "Un modelo que aprende a detectar correos spam analizando miles de emails etiquetados como 'spam' o 'no spam' usa:",
                    "options": [
                        "Aprendizaje no supervisado",
                        "Aprendizaje por refuerzo",
                        "Aprendizaje supervisado",
                        "Aprendizaje profundo",
                    ],
                    "correctIndex": 2,
                    "explanation": (
                        "Es aprendizaje supervisado: el modelo aprende de ejemplos con etiquetas conocidas (spam / no spam). "
                        "El aprendizaje profundo puede ser supervisado o no supervisado; es una técnica, no un paradigma."
                    ),
                    "points": 10,
                },
            ],
        },
    },
    {
        "entityType": "InteractiveLesson",
        "properties": {
            "lessonId": "ml-basics",
            "title": "Machine Learning: De los Datos al Modelo",
            "description": "Comprende el ciclo completo de un proyecto de ML y los algoritmos más importantes",
            "estimatedMinutes": 25,
            "difficulty": "beginner",
            "tags": ["Machine Learning", "Algoritmos", "Datos"],
            "concepts": ["supervised-learning", "model-training", "evaluation"],
            "prerequisites": ["intro-ai"],
            "blocks": [
                {
                    "type": "content",
                    "markdown": (
                        "# Machine Learning: De los Datos al Modelo\n\n"
                        "## ¿Por qué Machine Learning?\n\n"
                        "Los programas tradicionales siguen **reglas escritas por humanos**. El ML invierte este paradigma: "
                        "en lugar de escribir reglas, le damos **datos y ejemplos** y el algoritmo descubre las reglas por sí mismo.\n\n"
                        "```\n"
                        "Programación tradicional:  Datos + Reglas  →  Resultados\n"
                        "Machine Learning:          Datos + Resultados  →  Reglas (el modelo)\n"
                        "```\n\n"
                        "## Los algoritmos más importantes\n\n"
                        "### 1. Regresión Lineal\n"
                        "Predice valores continuos. Ejemplo: precio de una casa en función de su tamaño.\n\n"
                        "### 2. Regresión Logística\n"
                        "Clasifica en categorías. Ejemplo: ¿este tumor es maligno o benigno?\n\n"
                        "### 3. Árboles de Decisión\n"
                        "Divide el problema en preguntas sí/no. Muy interpretables.\n\n"
                        "### 4. Random Forest\n"
                        "Combina cientos de árboles para mayor precisión y robustez.\n\n"
                        "### 5. Redes Neuronales\n"
                        "Imitan el cerebro humano. Base del Deep Learning moderno."
                    ),
                },
                {
                    "type": "quiz",
                    "question": "Quieres predecir la temperatura de mañana en grados Celsius. ¿Qué tipo de problema es?",
                    "options": [
                        "Clasificación binaria",
                        "Clasificación multiclase",
                        "Regresión",
                        "Clustering",
                    ],
                    "correctIndex": 2,
                    "explanation": (
                        "Es un problema de regresión porque el resultado (temperatura) es un valor numérico continuo, "
                        "no una categoría. Clasificación sería si quisieras predecir 'hace calor / hace frío'."
                    ),
                    "points": 10,
                },
                {
                    "type": "content",
                    "markdown": (
                        "## El ciclo completo de un proyecto de ML\n\n"
                        "### Fase 1: Datos\n"
                        "- **Recolección**: ¿Qué datos necesito y de dónde los obtengo?\n"
                        "- **Limpieza**: Gestionar valores nulos, duplicados, outliers\n"
                        "- **Exploración (EDA)**: Entender distribuciones y correlaciones\n"
                        "- **Feature engineering**: Crear nuevas variables que ayuden al modelo\n\n"
                        "### Fase 2: Modelado\n"
                        "- **División train/test**: Separar datos para entrenar y evaluar (típicamente 80/20)\n"
                        "- **Entrenamiento**: El algoritmo ajusta sus parámetros minimizando el error\n"
                        "- **Validación cruzada**: Evitar sobreajuste (overfitting)\n\n"
                        "### Fase 3: Evaluación\n"
                        "Métricas según el tipo de problema:\n\n"
                        "| Tipo | Métricas clave |\n"
                        "|------|---------------|\n"
                        "| Regresión | MAE, RMSE, R² |\n"
                        "| Clasificación | Accuracy, Precision, Recall, F1, AUC-ROC |\n"
                        "| Clustering | Silhouette score, Davies-Bouldin |\n\n"
                        "### Fase 4: Producción\n"
                        "- Serializar el modelo (pickle, ONNX, TensorFlow SavedModel)\n"
                        "- Crear API para servir predicciones\n"
                        "- Monitorizar drift del modelo en el tiempo\n\n"
                        "> **Geoffrey Hinton**, **Yann LeCun** y **Yoshua Bengio** — los \"padrinos del Deep Learning\" — "
                        "recibieron el Premio Turing 2018 por revolucionar estas técnicas con redes neuronales profundas."
                    ),
                },
                {
                    "type": "quiz",
                    "question": "Tu modelo de clasificación tiene 99% de accuracy pero falla en detectar fraudes (que son el 1% de los datos). ¿Cuál es el problema?",
                    "options": [
                        "El modelo está subajustado (underfitting)",
                        "Las métricas son incorrectas",
                        "El dataset está desbalanceado — el modelo aprendió a predecir siempre 'no fraude'",
                        "Necesitas más datos de entrenamiento",
                    ],
                    "correctIndex": 2,
                    "explanation": (
                        "Este es el problema del dataset desbalanceado. Si el 99% son transacciones normales, un modelo que "
                        "siempre diga 'no fraude' tiene 99% accuracy pero detecta 0 fraudes. Por eso en estos casos se usa "
                        "Recall, F1 o AUC-ROC en lugar de accuracy."
                    ),
                    "points": 15,
                },
                {
                    "type": "exercise",
                    "prompt": (
                        "Diseña a alto nivel un sistema de ML para recomendar canciones en una app de música. Define: "
                        "(1) qué datos usarías, (2) qué tipo de problema es (supervisado/no supervisado), "
                        "(3) qué métrica usarías para evaluar si las recomendaciones son buenas, y "
                        "(4) un riesgo o limitación ética."
                    ),
                    "hints": [
                        "Piensa en Spotify: historial de escucha, likes, tiempo de escucha, skips…",
                        "¿Puedes medir si una recomendación fue 'buena'? ¿Cómo lo etiquetarías?",
                        "Considera el 'efecto burbuja': ¿el sistema te encerrará en los mismos géneros?",
                    ],
                },
                {
                    "type": "ai-interaction",
                    "context": (
                        "El estudiante está aprendiendo sobre ciclos de proyectos de ML y algoritmos. "
                        "Puede tener preguntas sobre casos prácticos, herramientas (Python, sklearn) o dilemas éticos."
                    ),
                    "suggestedQuestions": [
                        "¿Cómo elijo entre un árbol de decisión y una red neuronal para mi problema?",
                        "¿Qué es el overfitting exactamente y cómo lo evito?",
                        "¿Qué herramientas de Python se usan en proyectos reales de ML?",
                    ],
                },
                {
                    "type": "reflection",
                    "prompt": (
                        "El Machine Learning aprende de datos históricos, lo que significa que puede perpetuar "
                        "sesgos del pasado. Reflexiona sobre un escenario donde esto podría ser problemático."
                    ),
                    "guidingQuestions": [
                        "¿Qué pasaría si un sistema de contratación de empleo se entrenara con datos históricos de una empresa con poca diversidad?",
                        "¿Quién debería ser responsable de los errores de un modelo de ML?",
                        "¿Cómo equilibrarías la precisión de un modelo con su equidad (fairness)?",
                    ],
                },
            ],
        },
    },
    {
        "entityType": "InteractiveLesson",
        "properties": {
            "lessonId": "knowledge-graphs",
            "title": "Grafos de Conocimiento y Neo4j",
            "description": "Aprende cómo las bases de datos de grafos organizan el conocimiento y potencian la IA",
            "estimatedMinutes": 20,
            "difficulty": "intermediate",
            "tags": ["Knowledge Graph", "Neo4j", "Bases de Datos"],
            "concepts": ["graph-database", "cypher", "knowledge-representation"],
            "prerequisites": ["intro-ai"],
            "blocks": [
                {
                    "type": "content",
                    "markdown": (
                        "# Grafos de Conocimiento\n\n"
                        "## ¿Qué es un grafo?\n\n"
                        "Un **grafo** es una estructura matemática compuesta por:\n"
                        "- **Nodos** (vértices): representan entidades — personas, conceptos, lugares\n"
                        "- **Aristas** (relaciones): representan cómo están conectadas las entidades\n\n"
                        "Esta estructura captura algo que las tablas relacionales no pueden expresar fácilmente: "
                        "**la red de relaciones entre cosas**.\n\n"
                        "## De tabla relacional a grafo\n\n"
                        '**Base de datos relacional** para "Alan Turing trabajó en Bletchley Park":\n'
                        "```\n"
                        'Tabla Personas: id=1, nombre="Alan Turing"\n'
                        'Tabla Lugares:  id=5, nombre="Bletchley Park"\n'
                        "Tabla Trabajó:  persona_id=1, lugar_id=5\n"
                        "```\n\n"
                        "**Grafo** equivalente:\n"
                        "```\n"
                        "(Alan Turing) -[:TRABAJÓ_EN]→ (Bletchley Park)\n"
                        "```\n\n"
                        "El grafo es más natural para datos altamente conectados: redes sociales, mapas de conocimiento, "
                        "sistemas de recomendación.\n\n"
                        "## Neo4j: la base de datos de grafos más popular\n\n"
                        "Neo4j almacena datos como grafos nativos. Latzu usa Neo4j para:\n"
                        "1. El **esquema dinámico** de entidades (EntityType, EntityInstance)\n"
                        "2. Los **nodos de conocimiento** extraídos por IA (KnowledgeNode)\n"
                        "3. Las **sesiones de chat** y su historial"
                    ),
                },
                {
                    "type": "quiz",
                    "question": "¿En qué tipo de consulta destaca una base de datos de grafos frente a una relacional?",
                    "options": [
                        "Consultas simples sobre una sola tabla grande",
                        "Consultas de agregación como SUM o COUNT",
                        "Encontrar conexiones entre entidades a varios niveles de profundidad",
                        "Almacenar grandes archivos binarios",
                    ],
                    "correctIndex": 2,
                    "explanation": (
                        "Las bases de datos de grafos brillan en consultas de 'traversal': encontrar el camino entre "
                        "dos nodos, recomendar amigos de amigos, o detectar comunidades. En SQL esto requiere múltiples "
                        "JOINs que se vuelven lentos con profundidad."
                    ),
                    "points": 10,
                },
                {
                    "type": "content",
                    "markdown": (
                        "## Cypher: el lenguaje de consulta de Neo4j\n\n"
                        "Cypher es declarativo y visualmente intuitivo — las relaciones se escriben como flechas:\n\n"
                        "### Crear datos\n"
                        "```cypher\n"
                        "// Crear nodos\n"
                        'CREATE (turing:Persona {nombre: "Alan Turing", nacimiento: 1912})\n'
                        'CREATE (ml:Concepto {nombre: "Machine Learning"})\n\n'
                        "// Crear relación\n"
                        'MATCH (p:Persona {nombre: "Alan Turing"}), (c:Concepto {nombre: "Machine Learning"})\n'
                        "CREATE (p)-[:PIONERO_DE]->(c)\n"
                        "```\n\n"
                        "### Consultar\n"
                        "```cypher\n"
                        "// ¿Quién es pionero de qué conceptos?\n"
                        "MATCH (p:Persona)-[:PIONERO_DE]->(c:Concepto)\n"
                        "RETURN p.nombre, c.nombre\n\n"
                        "// Encontrar todo lo relacionado con Turing a 2 saltos\n"
                        'MATCH (turing:Persona {nombre: "Alan Turing"})-[*1..2]-(relacionado)\n'
                        "RETURN relacionado\n"
                        "```\n\n"
                        "## Grafos de Conocimiento en IA\n\n"
                        "| Aplicación | Cómo usa el grafo |\n"
                        "|-----------|------------------|\n"
                        "| **RAG** | Recupera contexto estructurado para enriquecer respuestas de LLM |\n"
                        "| **Recomendación** | Navega relaciones para sugerir contenido relevante |\n"
                        "| **Búsqueda semántica** | Combina vectores con estructura de grafo |\n"
                        "| **Detección de fraude** | Encuentra patrones de conexión anómalos |\n\n"
                        "> **Latzu** usa exactamente este patrón: extrae KnowledgeNodes de textos con IA, "
                        "los almacena en Neo4j con embeddings vectoriales, y los recupera mediante RAG para "
                        "enriquecer las respuestas del chat."
                    ),
                },
                {
                    "type": "exercise",
                    "prompt": (
                        "Modela en papel (o texto) un grafo de conocimiento para una biblioteca universitaria. "
                        "Define: (1) al menos 4 tipos de nodos, (2) al menos 5 tipos de relaciones entre ellos, "
                        "y (3) escribe en pseudocódigo Cypher una consulta para 'encontrar todos los libros sobre "
                        "Machine Learning escritos por profesores de esta universidad'."
                    ),
                    "hints": [
                        "Nodos posibles: Libro, Autor, Tema, Departamento, Estudiante, Curso…",
                        "Relaciones posibles: ESCRITO_POR, PERTENECE_A, TRATA_SOBRE, PRESTADO_A, PARTE_DE…",
                        "La consulta necesitará encadenar varios MATCH para conectar Libro → Tema y Autor → Departamento",
                    ],
                },
                {
                    "type": "ai-interaction",
                    "context": (
                        "El estudiante está aprendiendo sobre grafos de conocimiento y Neo4j. Tiene acceso a la "
                        "base de datos Neo4j de Latzu con nodos reales. Puede hacer preguntas técnicas sobre "
                        "Cypher, modelado de datos o cómo Latzu usa Neo4j internamente."
                    ),
                    "suggestedQuestions": [
                        "¿Cómo Latzu extrae entidades de un texto para crear nodos en Neo4j?",
                        "¿Qué diferencia hay entre un vector embedding y un grafo de conocimiento?",
                        "¿Puedo usar Cypher para consultar los datos que acabo de crear con el seed script?",
                    ],
                },
                {
                    "type": "reflection",
                    "prompt": (
                        "Los grafos de conocimiento pueden representar redes de personas, sus relaciones y "
                        "comportamientos. Reflexiona sobre las implicaciones éticas de construir este tipo de sistemas."
                    ),
                    "guidingQuestions": [
                        "¿Qué diferencia hay entre un grafo de conocimiento académico y un grafo de vigilancia?",
                        "¿Quién debería controlar los grafos de conocimiento que contienen datos personales?",
                        "¿Cómo el diseño del modelo de datos (qué relaciones capturas) refleja sesgos e intenciones?",
                    ],
                },
                {
                    "type": "quiz",
                    "question": "En Neo4j, ¿qué hace la siguiente consulta Cypher?\n`MATCH (a:Persona)-[:CONOCE*2..3]->(b:Persona) RETURN b.nombre`",
                    "options": [
                        "Devuelve personas que se conocen directamente",
                        "Devuelve personas conectadas a través de 2 o 3 intermediarios",
                        "Crea relaciones entre personas",
                        "Elimina personas que se conocen",
                    ],
                    "correctIndex": 1,
                    "explanation": (
                        "`*2..3` significa 'entre 2 y 3 saltos'. La consulta navega la red de conocidos y devuelve "
                        "personas que están a 2 o 3 grados de separación. Es como 'amigos de amigos de amigos' en "
                        "una red social."
                    ),
                    "points": 15,
                },
            ],
        },
    },
    {
        "entityType": "InteractiveLesson",
        "properties": {
            "lessonId": "rag-sistemas",
            "title": "RAG: Conectando IA con tu Conocimiento",
            "description": "Descubre cómo Latzu usa RAG para que el chat responda con tus propios datos",
            "estimatedMinutes": 20,
            "difficulty": "intermediate",
            "tags": ["RAG", "LLM", "Embeddings", "Búsqueda Semántica"],
            "concepts": ["rag", "vector-search", "llm-grounding"],
            "prerequisites": ["intro-ai", "knowledge-graphs"],
            "blocks": [
                {
                    "type": "content",
                    "markdown": (
                        "# RAG: Retrieval-Augmented Generation\n\n"
                        "## El problema de los LLMs \"sin memoria\"\n\n"
                        "Los modelos de lenguaje grandes (LLMs) como Gemini o GPT tienen dos limitaciones clave:\n"
                        "1. **Conocimiento estático**: saben lo que había en internet hasta su fecha de entrenamiento\n"
                        "2. **Sin acceso a tu información privada**: no saben nada de tus documentos, notas o empresa\n\n"
                        "RAG resuelve ambos problemas.\n\n"
                        "## ¿Qué es RAG?\n\n"
                        "**Retrieval-Augmented Generation** es una técnica que combina:\n\n"
                        "1. **Retrieval** (Recuperación): Busca información relevante en una base de conocimiento\n"
                        "2. **Augmented** (Aumentado): Añade esa información como contexto al prompt del LLM\n"
                        "3. **Generation** (Generación): El LLM genera una respuesta fundamentada en ese contexto\n\n"
                        "```\n"
                        "Tu pregunta\n"
                        "    ↓\n"
                        "[Búsqueda semántica] ← Base de conocimiento (Neo4j + vectores)\n"
                        "    ↓\n"
                        "Contexto relevante\n"
                        "    ↓\n"
                        '[LLM] ← "Responde usando ESTE contexto: ..."\n'
                        "    ↓\n"
                        "Respuesta fundamentada\n"
                        "```"
                    ),
                },
                {
                    "type": "quiz",
                    "question": "¿Cuál es la principal ventaja de RAG frente a hacer fine-tuning de un LLM con tus datos?",
                    "options": [
                        "RAG genera respuestas más largas",
                        "RAG actualiza la base de conocimiento en tiempo real sin reentrenar el modelo",
                        "RAG es más preciso en matemáticas",
                        "RAG no necesita GPU",
                    ],
                    "correctIndex": 1,
                    "explanation": (
                        "El fine-tuning 'hornea' el conocimiento en los pesos del modelo — costoso, lento y difícil "
                        "de actualizar. RAG separa el conocimiento del modelo: puedes añadir o modificar documentos "
                        "en la base de conocimiento y el LLM los usará inmediatamente en la siguiente consulta."
                    ),
                    "points": 10,
                },
                {
                    "type": "content",
                    "markdown": (
                        "## Cómo funciona la búsqueda semántica (el corazón de RAG)\n\n"
                        "La búsqueda tradicional busca palabras exactas. La búsqueda semántica busca **significado**.\n\n"
                        "### Embeddings: convertir texto en vectores\n\n"
                        "Un **embedding** es una representación numérica de un texto en un espacio de alta dimensión "
                        "(típicamente 768 o 1536 dimensiones). Textos con significado similar quedan cerca en ese espacio.\n\n"
                        "```\n"
                        '"perro" → [0.2, -0.5, 0.8, ..., 0.1]  (768 números)\n'
                        '"can"   → [0.21, -0.48, 0.79, ..., 0.09]  ← muy cercano al anterior\n'
                        '"mesa"  → [-0.7, 0.3, -0.1, ..., 0.6]   ← muy diferente\n'
                        "```\n\n"
                        "### Cómo Latzu implementa RAG\n\n"
                        "1. **Ingestión** (Knowledge page):\n"
                        "   - El usuario pega un texto o URL de YouTube\n"
                        "   - Gemini extrae entidades y relaciones → nodos en Neo4j\n"
                        "   - Se generan embeddings con `text-embedding-004` para cada nodo\n\n"
                        "2. **Recuperación** (en cada mensaje de chat):\n"
                        "   - El mensaje del usuario se convierte en un embedding\n"
                        "   - Neo4j busca los nodos más similares (`db.index.vector.queryNodes`)\n"
                        "   - Se seleccionan los top-5 resultados con score ≥ 0.7\n\n"
                        "3. **Generación**:\n"
                        "   - Los nodos recuperados se incluyen en el prompt como contexto\n"
                        "   - Gemini genera una respuesta que cita y usa ese conocimiento\n\n"
                        "## ¿Por qué grafos + vectores?\n\n"
                        "La combinación es poderosa:\n"
                        "- **Vectores** capturan similitud semántica (¿qué texto es relevante?)\n"
                        "- **Grafos** capturan estructura y relaciones (¿cómo están conectados los conceptos?)"
                    ),
                },
                {
                    "type": "exercise",
                    "prompt": (
                        "Diseña el pipeline RAG para un asistente de soporte técnico de una empresa de software. "
                        "Define: (1) qué documentos ingresarías en la base de conocimiento, "
                        "(2) cómo manejarías documentos que se actualizan frecuentemente, "
                        "(3) cómo evaluarías si las respuestas RAG son buenas, y "
                        "(4) qué harías cuando el retrieval no encuentra nada relevante."
                    ),
                    "hints": [
                        "Documentos posibles: manuales de usuario, tickets de soporte resueltos, changelogs, FAQs…",
                        "Para documentos que cambian: versioning, timestamps, invalidación de embeddings antiguos…",
                        "Métricas RAG: Faithfulness (¿la respuesta viene del contexto?), Relevance (¿el retrieval fue bueno?)",
                        "Fallback: el LLM puede responder con conocimiento general + avisar que no encontró contexto específico",
                    ],
                },
                {
                    "type": "ai-interaction",
                    "context": (
                        "El estudiante está aprendiendo sobre RAG y puede querer entender exactamente cómo Latzu "
                        "lo implementa, o explorar casos de uso avanzados como RAG con grafos (GraphRAG)."
                    ),
                    "suggestedQuestions": [
                        "¿Puedes mostrarme cómo Latzu construye el prompt con el contexto RAG?",
                        "¿Qué es GraphRAG y en qué mejora al RAG tradicional?",
                        "¿Cómo sé si el chat está usando mi conocimiento o respondiendo 'de memoria'?",
                    ],
                },
                {
                    "type": "reflection",
                    "prompt": (
                        "RAG permite a los LLMs acceder a documentos privados de empresas: manuales, contratos, "
                        "datos de clientes. Reflexiona sobre los riesgos de seguridad y privacidad de este enfoque."
                    ),
                    "guidingQuestions": [
                        "¿Qué documentos NO deberían nunca entrar en la base de conocimiento de un RAG corporativo?",
                        "¿Cómo podrías 'contaminar' un sistema RAG con datos maliciosos? (prompt injection)",
                        "¿Qué controles de acceso necesita un sistema RAG que maneja datos sensibles?",
                    ],
                },
                {
                    "type": "quiz",
                    "question": "En el sistema RAG de Latzu, si escribes en el chat '¿Qué es el aprendizaje supervisado?' después de haber extraído texto sobre ML, ¿qué pasará?",
                    "options": [
                        "El LLM responderá solo con su conocimiento de entrenamiento, ignorando Neo4j",
                        "La pregunta se convierte en un embedding, se buscan nodos similares en Neo4j, y esos nodos se incluyen como contexto en el prompt a Gemini",
                        "Se hará una búsqueda de palabras exactas en los textos ingestados",
                        "El sistema buscará en internet en tiempo real",
                    ],
                    "correctIndex": 1,
                    "explanation": (
                        "Exactamente cómo funciona Latzu: (1) embedding del mensaje, (2) búsqueda vectorial en Neo4j "
                        "con `db.index.vector.queryNodes`, (3) los top nodos se pasan como contexto a Gemini con el "
                        "prompt 'Responde usando este contexto: [nodos]'. Si no hay nada relevante, Gemini responde "
                        "con conocimiento general."
                    ),
                    "points": 15,
                },
            ],
        },
    },
]

PATH_DATA = [
    {
        "entityType": "LearningPath",
        "properties": {
            "pathId": "ai-fundamentals",
            "title": "Fundamentos de IA y Machine Learning",
            "description": "De cero a entender cómo las máquinas aprenden. Sin código, con ejemplos reales.",
            "lessons": ["intro-ai", "ml-basics"],
            "estimatedHours": 1,
            "difficulty": "beginner",
            "tags": ["IA", "Machine Learning", "Fundamentos"],
            "outcomes": [
                "Entender qué es la IA y sus tipos",
                "Conocer el ciclo completo de un proyecto de ML",
                "Saber elegir el algoritmo adecuado para cada problema",
            ],
        },
    },
    {
        "entityType": "LearningPath",
        "properties": {
            "pathId": "ai-knowledge-systems",
            "title": "IA con Grafos y RAG",
            "description": "Cómo Latzu conecta tu conocimiento con la IA usando Neo4j y Retrieval-Augmented Generation.",
            "lessons": ["knowledge-graphs", "rag-sistemas"],
            "estimatedHours": 1,
            "difficulty": "intermediate",
            "tags": ["Knowledge Graph", "RAG", "Neo4j", "LLM"],
            "outcomes": [
                "Modelar datos como grafos en Neo4j",
                "Entender cómo funciona la búsqueda semántica con embeddings",
                "Construir un sistema RAG que responde con tu propio conocimiento",
            ],
        },
    },
]


KNOWLEDGE_TEXTS = [
    {
        "text": textwrap.dedent("""\
            El Aprendizaje Automático (Machine Learning) es una rama de la Inteligencia Artificial
            que permite a los sistemas informáticos aprender y mejorar automáticamente a partir de
            la experiencia sin ser programados explícitamente para cada tarea. Los algoritmos de ML
            construyen modelos matemáticos basados en datos de entrenamiento para hacer predicciones
            o tomar decisiones.

            Los principales tipos de aprendizaje automático son: el aprendizaje supervisado, donde
            el modelo aprende de ejemplos etiquetados; el aprendizaje no supervisado, que encuentra
            patrones en datos sin etiquetar; y el aprendizaje por refuerzo, donde un agente aprende
            interactuando con un entorno y recibiendo recompensas.

            Geoffrey Hinton, Yann LeCun y Yoshua Bengio son conocidos como los "padrinos del
            deep learning" y recibieron el Premio Turing en 2018 por sus contribuciones al
            aprendizaje profundo con redes neuronales artificiales.
        """),
        "sourceRef": "seed:machine-learning-intro",
        "hint": "informative",
    },
    {
        "text": textwrap.dedent("""\
            Los Grafos de Conocimiento (Knowledge Graphs) son estructuras de datos que representan
            información como una red de entidades y relaciones entre ellas. Cada entidad es un nodo
            y cada relación es un arco con una etiqueta semántica. Esta representación permite a los
            sistemas de IA razonar sobre las conexiones entre conceptos.

            Neo4j es la base de datos de grafos más utilizada del mundo. Utiliza el lenguaje de
            consulta Cypher para navegar y manipular el grafo. La plataforma Latzu usa Neo4j para
            almacenar tanto el esquema de entidades dinámico como los nodos de conocimiento
            extraídos por la IA.

            La combinación de grafos de conocimiento con modelos de lenguaje (LLMs) permite
            implementar la técnica RAG (Retrieval-Augmented Generation), que fundamenta las
            respuestas del modelo en hechos verificables almacenados en el grafo.
        """),
        "sourceRef": "seed:knowledge-graphs",
        "hint": "informative",
    },
    {
        "text": textwrap.dedent("""\
            Alan Turing nació en Londres en 1912 y es considerado el padre de la informática
            teórica y de la inteligencia artificial. Durante la Segunda Guerra Mundial trabajó en
            Bletchley Park descifrando mensajes del código Enigma alemán, contribuyendo decisivamente
            al fin del conflicto. Propuso el famoso Test de Turing en 1950, una prueba para evaluar
            si una máquina puede exhibir comportamiento inteligente indistinguible del humano.

            Grace Hopper, almirante de la Marina de Estados Unidos, fue una de las primeras
            programadoras de la computadora Mark I en Harvard. Inventó el primer compilador de la
            historia en 1952, el A-0, y fue fundamental en el desarrollo del lenguaje COBOL.
            Su filosofía era que la programación debía ser más accesible y que los ordenadores
            debían ser capaces de entender un lenguaje similar al inglés.
        """),
        "sourceRef": "seed:computing-pioneers",
        "hint": "narrative",
    },
    {
        "text": textwrap.dedent("""\
            La arquitectura de microservicios divide una aplicación en servicios pequeños e
            independientes que se comunican entre sí a través de APIs bien definidas. Cada servicio
            tiene una responsabilidad única, puede desplegarse de forma independiente y puede estar
            escrito en diferentes lenguajes de programación.

            Latzu es una plataforma de microservicios con dos servicios principales: el Entity API
            gestiona los esquemas de datos dinámicos almacenados como grafos en Neo4j, mientras que
            el AI Service orquesta los modelos Gemini de Google para extracción de conocimiento,
            generación de embeddings vectoriales y chat con RAG. El frontend en Next.js se comunica
            con ambos servicios directamente via GraphQL usando Apollo Client.
        """),
        "sourceRef": "seed:latzu-architecture",
        "hint": "informative",
    },
]


# ─── Mutations / Queries ─────────────────────────────────────────────────────

CREATE_DEMO_USER = "POST"   # sentinel — handled by direct HTTP, not gql()

CREATE_RELATIONSHIP = """
mutation CreateRel($fromId: String!, $toId: String!, $type: String!) {
  createEntityRelationship(fromId: $fromId, toId: $toId, relationshipType: $type) {
    fromId
    toId
    relationshipType
  }
}
"""

LIST_ENTITIES_BY_TYPE = """
query ListByType($entityType: String!) {
  entities(entityType: $entityType, limit: 100) {
    items {
      id
      properties
    }
  }
}
"""

CREATE_ENTITY_TYPE = """
mutation CreateEntityType($input: CreateEntityTypeInput!) {
  createEntityType(input: $input) {
    name
    description
    properties { name type required }
  }
}
"""

CREATE_ENTITY = """
mutation CreateEntity($input: CreateEntityInput!) {
  createEntity(input: $input) {
    id
    entityType
    properties
  }
}
"""

EXTRACT_TEXT = """
mutation ExtractText($input: ExtractTextInput!) {
  extractText(input: $input) {
    contentType
    nodesCreated
    relationshipsCreated
    summary
    sourceRef
  }
}
"""

LIST_ENTITY_TYPES = """
query {
  entityTypes { name }
}
"""


# ─── Main ─────────────────────────────────────────────────────────────────────

def seed_demo_users(client: httpx.Client) -> None:
    header("0.5 / 4  —  Demo Users  (port 8000)")

    demo_accounts = [
        {"email": "demo@latzu.com",          "password": "demo123",   "label": "demo@latzu.com / demo123"},
        {"email": "estudiante@latzu.com",    "password": "latzu123",  "label": "estudiante@latzu.com / latzu123"},
        {"email": "profesional@latzu.com",   "password": "latzu123",  "label": "profesional@latzu.com / latzu123"},
    ]

    for account in demo_accounts:
        try:
            resp = client.post(
                API_URL.replace("/graphql", "/api/auth/login"),
                json={"email": account["email"], "password": account["password"]},
                timeout=10,
            )
            if resp.status_code in (200, 201):
                ok(f"User ready: {account['label']}")
            else:
                fail(f"{account['email']}: {resp.text[:80]}")
        except Exception as exc:
            fail(f"{account['email']}: {exc}")

    info("These accounts can be used immediately on the login page")


def seed_entity_types(client: httpx.Client) -> set[str]:
    header("1 / 3  —  Entity Types  (port 8000)")
    existing_names: set[str] = set()

    # Fetch existing types to skip duplicates gracefully
    try:
        data = gql(client, API_URL, LIST_ENTITY_TYPES)
        existing_names = {t["name"] for t in data.get("entityTypes", [])}
        if existing_names:
            info(f"Already in DB: {', '.join(sorted(existing_names))}")
    except Exception as exc:
        fail(f"Could not list existing types: {exc}")
        return existing_names

    created = 0
    for et in ENTITY_TYPES:
        if et["name"] in existing_names:
            skip(f"EntityType '{et['name']}' already exists — skipping")
            continue
        try:
            gql(client, API_URL, CREATE_ENTITY_TYPE, {"input": et})
            ok(f"Created EntityType '{et['name']}' with {len(et['properties'])} properties")
            existing_names.add(et["name"])
            created += 1
        except Exception as exc:
            fail(f"EntityType '{et['name']}': {exc}")

    info(f"Done — {created} new types created, {len(ENTITY_TYPES) - created} skipped")
    return existing_names


def seed_entity_instances(client: httpx.Client, existing_types: set[str]) -> None:
    header("2 / 3  —  Entity Instances  (port 8000)")
    created = skipped = failed = 0

    for inst in ENTITY_INSTANCES:
        et = inst["entityType"]
        name = inst["properties"].get("nombre") or inst["properties"].get("titulo", "?")
        if et not in existing_types:
            skip(f"{et} '{name}' — type not available, skipping")
            skipped += 1
            continue
        try:
            data = gql(client, API_URL, CREATE_ENTITY, {"input": inst})
            record = data["createEntity"]
            ok(f"[{et}] {name}  →  id: {record['id'][:8]}…")
            created += 1
        except Exception as exc:
            # Likely already exists (no unique constraint on instances, but show it)
            fail(f"[{et}] {name}: {exc}")
            failed += 1

    info(f"Done — {created} created, {skipped} skipped, {failed} failed")


def seed_relationships(client: httpx.Client) -> None:
    header("3 / 4  —  Entity Relationships  (port 8000)")

    # Fetch all instances so we can look up IDs by property values
    def fetch_by_type(entity_type: str) -> dict[str, str]:
        """Returns {display_name: id} for a given type."""
        try:
            data = gql(client, API_URL, LIST_ENTITIES_BY_TYPE, {"entityType": entity_type})
            result = {}
            for item in data.get("entities", {}).get("items", []):
                props = item["properties"]
                name = (
                    props.get("lessonId")   # Leccion primary key
                    or props.get("nombre")
                    or props.get("titulo")
                    or item["id"]
                )
                result[name] = item["id"]
            return result
        except Exception as exc:
            fail(f"Could not fetch {entity_type} instances: {exc}")
            return {}

    personas      = fetch_by_type("Persona")
    conceptos     = fetch_by_type("Concepto")
    libros        = fetch_by_type("Libro")
    organizaciones= fetch_by_type("Organizacion")
    lecciones     = fetch_by_type("Leccion")

    info(f"Loaded: {len(personas)} Personas, {len(conceptos)} Conceptos, "
         f"{len(libros)} Libros, {len(organizaciones)} Organizaciones, "
         f"{len(lecciones)} Lecciones")

    # ── Define relationships ─────────────────────────────────────────────────
    # Format: (from_name, from_dict, relationship_type, to_name, to_dict)
    relationships = [
        # Personas → Organizaciones  (TRABAJA_EN)
        ("Geoffrey Hinton",  personas, "TRABAJA_EN", "Google DeepMind",  organizaciones),
        ("Yann LeCun",       personas, "TRABAJA_EN", "Google DeepMind",  organizaciones),

        # Personas → Conceptos  (PIONERO_DE)
        ("Alan Turing",      personas, "PIONERO_DE", "Aprendizaje Automático", conceptos),
        ("Geoffrey Hinton",  personas, "PIONERO_DE", "Aprendizaje Automático", conceptos),
        ("Yann LeCun",       personas, "PIONERO_DE", "Aprendizaje Automático", conceptos),

        # Conceptos → Conceptos  (PARTE_DE / HABILITA)
        ("Aprendizaje Automático",          conceptos, "HABILITA", "Retrieval-Augmented Generation", conceptos),
        ("Grafo de Conocimiento",           conceptos, "HABILITA", "Retrieval-Augmented Generation", conceptos),

        # Lecciones → Conceptos  (ENSEÑA)
        ("intro-ai",         lecciones, "ENSEÑA", "Aprendizaje Automático",          conceptos),
        ("ml-basics",        lecciones, "ENSEÑA", "Aprendizaje Automático",          conceptos),
        ("knowledge-graphs", lecciones, "ENSEÑA", "Grafo de Conocimiento",           conceptos),
        ("rag-sistemas",     lecciones, "ENSEÑA", "Retrieval-Augmented Generation",  conceptos),
        ("rag-sistemas",     lecciones, "ENSEÑA", "Grafo de Conocimiento",           conceptos),

        # Lecciones → Lecciones  (PREREQUISITO_DE)
        ("intro-ai",         lecciones, "PREREQUISITO_DE", "ml-basics",        lecciones),
        ("intro-ai",         lecciones, "PREREQUISITO_DE", "knowledge-graphs", lecciones),
        ("knowledge-graphs", lecciones, "PREREQUISITO_DE", "rag-sistemas",     lecciones),

        # Libros → Conceptos  (TRATA_SOBRE)
        ("Clean Code",                          libros, "TRATA_SOBRE", "Aprendizaje Automático",          conceptos),
        ("Designing Data-Intensive Applications",libros, "TRATA_SOBRE", "Grafo de Conocimiento",          conceptos),

        # Organizaciones → Conceptos  (INVESTIGA)
        ("Google DeepMind", organizaciones, "INVESTIGA", "Aprendizaje Automático",         conceptos),
        ("Google DeepMind", organizaciones, "INVESTIGA", "Retrieval-Augmented Generation", conceptos),
        ("Neo4j Inc.",      organizaciones, "INVESTIGA", "Grafo de Conocimiento",          conceptos),
    ]

    created = skipped = 0
    for from_name, from_dict, rel_type, to_name, to_dict in relationships:
        from_id = from_dict.get(from_name)
        to_id   = to_dict.get(to_name)

        if not from_id:
            skip(f"'{from_name}' not found — skipping {rel_type}")
            skipped += 1
            continue
        if not to_id:
            skip(f"'{to_name}' not found — skipping {rel_type}")
            skipped += 1
            continue

        try:
            gql(client, API_URL, CREATE_RELATIONSHIP, {
                "fromId": from_id,
                "toId": to_id,
                "type": rel_type,
            })
            ok(f"({from_name}) -[:{rel_type}]→ ({to_name})")
            created += 1
        except Exception as exc:
            fail(f"({from_name}) -[:{rel_type}]→ ({to_name}): {exc}")

    info(f"Done — {created} relationships created, {skipped} skipped")


def seed_interactive_lessons(client: httpx.Client, existing_types: set[str]) -> None:
    header("3.5 / 4  —  Interactive Lessons & Learning Paths  (port 8000)")
    created = skipped = failed = 0

    all_instances = LESSONS_DATA + PATH_DATA
    for inst in all_instances:
        et = inst["entityType"]
        props = inst["properties"]
        label = props.get("title", props.get("lessonId", props.get("pathId", "?")))
        if et not in existing_types:
            skip(f"{et} '{label}' — tipo no disponible, omitiendo")
            skipped += 1
            continue
        try:
            data = gql(client, API_URL, CREATE_ENTITY, {"input": inst})
            record = data["createEntity"]
            ok(f"[{et}] {label}  →  id: {record['id'][:8]}…")
            created += 1
        except Exception as exc:
            fail(f"[{et}] {label}: {exc}")
            failed += 1

    info(f"Done — {created} created, {skipped} skipped, {failed} failed")


def seed_knowledge_graph(client: httpx.Client) -> None:
    header("4 / 4  —  Knowledge Graph Extractions  (port 8001)")

    for item in KNOWLEDGE_TEXTS:
        label = item["sourceRef"]
        snippet = item["text"].strip().split("\n")[0][:70] + "…"
        try:
            data = gql(client, AI_URL, EXTRACT_TEXT, {
                "input": {
                    "text": item["text"],
                    "sourceRef": item["sourceRef"],
                    "hint": item["hint"],
                }
            })
            r = data["extractText"]
            ok(
                f"{label}\n"
                f"       type={r['contentType']}  "
                f"nodes={r['nodesCreated']}  "
                f"rels={r['relationshipsCreated']}\n"
                f"       {DIM}{snippet}{RESET}"
            )
        except Exception as exc:
            msg = str(exc)
            if any(k in msg.lower() for k in ("api key", "api_key", "gemini_api_key", "not valid", "invalid")):
                skip(f"{label} — Gemini API key missing or invalid (set GEMINI_API_KEY in .env)")
            elif "Connection" in msg or "ConnectError" in msg:
                skip(f"{label} — AI Service not reachable at {AI_URL}")
            else:
                fail(f"{label}: {msg}")


def check_service(client: httpx.Client, url: str, name: str) -> bool:
    try:
        # Introspection ping — works without any schema knowledge
        resp = client.post(url, json={"query": "{ __typename }"}, timeout=5)
        resp.raise_for_status()
        ok(f"{name} is reachable at {url}")
        return True
    except Exception as exc:
        fail(f"{name} NOT reachable at {url}: {exc}")
        return False


def main() -> None:
    print(f"\n{BOLD}{'='*54}")
    print("  Latzu Seed Script — Demo Data Population")
    print(f"{'='*54}{RESET}")
    print(f"  Entity API : {API_URL}")
    print(f"  AI Service : {AI_URL}")

    with httpx.Client() as client:
        # ── Health checks ──────────────────────────────────────────────────────
        header("0 / 3  —  Service Health Checks")
        api_ok = check_service(client, API_URL, "Entity API :8000")
        ai_ok  = check_service(client, AI_URL,  "AI Service :8001")

        if not api_ok:
            print(f"\n{RED}{BOLD}Entity API is not running. Start it with:{RESET}")
            print("  poetry run uvicorn apps.api.main:app --reload --port 8000\n")
            sys.exit(1)

        # ── Seed ──────────────────────────────────────────────────────────────
        seed_demo_users(client)
        existing_types = seed_entity_types(client)
        seed_entity_instances(client, existing_types)
        seed_interactive_lessons(client, existing_types)

        seed_relationships(client)

        if ai_ok:
            seed_knowledge_graph(client)
        else:
            header("4 / 4  —  Knowledge Graph Extractions  (port 8001)")
            skip("AI Service not running — skipping extractions")
            print(f"  {DIM}Start it with: poetry run uvicorn apps.ai.main:app --reload --port 8001{RESET}")

    # ── Summary ───────────────────────────────────────────────────────────────
    print(f"\n{BOLD}{GREEN}{'─'*54}")
    print("  Seeding complete!")
    print(f"{'─'*54}{RESET}")
    print(f"  Open {CYAN}http://localhost:8000/graphql{RESET} to explore Entity API")
    print(f"  Open {CYAN}http://localhost:8001/graphql{RESET} to explore AI Service")
    print(f"  Open {CYAN}http://localhost:3000{RESET} to see the frontend\n")


if __name__ == "__main__":
    main()
