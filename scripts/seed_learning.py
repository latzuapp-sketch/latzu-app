"""Seed the full Latzu domain graph.

18 domains across 7 categories. Each domain has skills → concepts → units (lesson + quiz).
Objectives are created per domain and link to all their concepts via REQUIRES.

Usage:
    poetry run python scripts/seed_learning.py

To wipe and re-seed:
    poetry run python scripts/seed_learning.py --reset
"""

import asyncio
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.db import connect, disconnect, run_write, run_write_autocommit
from apps.ai.services.learning.graph import ensure_learning_constraints

# ─── Data ──────────────────────────────────────────────────────────────────────
#
# Each concept: (id_slug, name, description, base_credits, depends_on)
# depends_on: list of (concept_id_slug, hard: bool)
# Units auto-generated per concept: 1 lesson + 1 quiz
# Difficulty auto-derived: (credits - 4) / 10 + 0.2
# Est minutes: lesson = 20+(credits-4)*5, quiz = 10+(credits-4)*2

DOMAINS = [
    # ─────────────────────────────────────────────────────────────────────────
    # 1. NÚCLEO TECNOLÓGICO
    # ─────────────────────────────────────────────────────────────────────────
    {
        "id": "domain:ing-software",
        "name": "Ingeniería de Software",
        "description": "Diseño y construcción de sistemas de software profesionales",
        "category": "Núcleo tecnológico",
        "objective": ("obj:ing-software", "Dominar Ingeniería de Software"),
        "skills": [
            {
                "id": "skill:backend",
                "name": "Backend Development",
                "description": "APIs, microservicios y lógica de servidor",
                "concepts": [
                    ("concept:apis-rest",      "APIs REST",                        "Diseño e implementación de APIs RESTful",             5, []),
                    ("concept:microservicios", "Microservicios",                   "Arquitectura de microservicios y comunicación",       7, [("concept:apis-rest", True)]),
                    ("concept:auth-backend",   "Autenticación y Autorización",     "JWT, OAuth2, sesiones y control de acceso",           6, [("concept:apis-rest", False)]),
                ],
            },
            {
                "id": "skill:frontend",
                "name": "Frontend Moderno",
                "description": "Interfaces reactivas con frameworks modernos",
                "concepts": [
                    ("concept:componentes",    "Componentes y Estado",             "Componentización, props, estado local",               5, []),
                    ("concept:estado-global",  "Gestión de Estado Global",         "Redux, Zustand, Context API y patrones de estado",    6, [("concept:componentes", False)]),
                    ("concept:perf-frontend",  "Performance Frontend",             "Code splitting, lazy loading y métricas Web Vitals",  6, [("concept:componentes", False)]),
                ],
            },
            {
                "id": "skill:arquitectura-sistemas",
                "name": "Arquitectura de Sistemas",
                "description": "Diseño de sistemas escalables y mantenibles",
                "concepts": [
                    ("concept:patrones-diseno","Patrones de Diseño",               "SOLID, DDD, patrones GoF y sus aplicaciones",         7, []),
                    ("concept:diseno-escalable","Diseño Escalable",                "Sharding, caching, balanceo de carga y CDN",          8, [("concept:patrones-diseno", False)]),
                    ("concept:event-driven",   "Arquitectura Event-Driven",        "Eventos, colas, pub/sub y CQRS",                      7, [("concept:patrones-diseno", False)]),
                ],
            },
        ],
    },
    {
        "id": "domain:ia",
        "name": "Inteligencia Artificial",
        "description": "LLMs, agentes autónomos y fine-tuning de modelos",
        "category": "Núcleo tecnológico",
        "objective": ("obj:ia", "Dominar Inteligencia Artificial Aplicada"),
        "skills": [
            {
                "id": "skill:llms-prompting",
                "name": "LLMs y Prompting",
                "description": "Modelos de lenguaje, prompting y contexto",
                "concepts": [
                    ("concept:fundamentos-llm","Fundamentos de LLMs",              "Transformers, tokenización y cómo generan texto",     5, []),
                    ("concept:prompting-avanzado","Prompting Avanzado",            "Chain-of-thought, few-shot, system prompts y formato",6, [("concept:fundamentos-llm", True)]),
                    ("concept:rag-embeddings", "RAG y Embeddings",                 "Retrieval-Augmented Generation e índices vectoriales",7, [("concept:fundamentos-llm", True)]),
                ],
            },
            {
                "id": "skill:fine-tuning",
                "name": "Fine-tuning",
                "description": "Adaptación de modelos a dominios específicos",
                "concepts": [
                    ("concept:datasets-prep",  "Datasets y Preparación",           "Curación, limpieza y formato de datos para entrenamiento",7,[]),
                    ("concept:finetuning-practica","Fine-tuning en Práctica",     "LoRA, QLoRA y fine-tuning con Hugging Face",          8, [("concept:datasets-prep", True)]),
                ],
            },
            {
                "id": "skill:agentes-autonomos",
                "name": "Agentes Autónomos",
                "description": "Sistemas de IA que actúan y razonan de forma autónoma",
                "concepts": [
                    ("concept:arq-agentes",    "Arquitectura de Agentes",          "Loops de razonamiento, memoria y planning",           7, [("concept:fundamentos-llm", False)]),
                    ("concept:tool-calling",   "Tool Calling y Orquestación",      "Function calling, MCP y sistemas multi-agente",       8, [("concept:arq-agentes", True)]),
                ],
            },
        ],
    },
    {
        "id": "domain:ciencia-datos",
        "name": "Ciencia de Datos",
        "description": "Análisis, modelado y visualización para convertir datos en decisiones",
        "category": "Núcleo tecnológico",
        "objective": ("obj:ciencia-datos", "Dominar Ciencia de Datos"),
        "skills": [
            {
                "id": "skill:analisis-datos",
                "name": "Análisis de Datos",
                "description": "Exploración, limpieza y estadística descriptiva",
                "concepts": [
                    ("concept:exploracion-limpieza","Exploración y Limpieza de Datos","EDA, valores nulos, outliers y pandas",           5, []),
                    ("concept:estadistica-descriptiva","Estadística Descriptiva",  "Media, varianza, distribuciones y correlaciones",     5, []),
                ],
            },
            {
                "id": "skill:modelado-predictivo",
                "name": "Modelado Predictivo",
                "description": "Machine learning clásico y evaluación de modelos",
                "concepts": [
                    ("concept:ml-clasico",     "Machine Learning Clásico",         "Regresión, clasificación, árboles y ensambles",       7, [("concept:estadistica-descriptiva", False)]),
                    ("concept:eval-modelos",   "Evaluación de Modelos",            "Métricas, validación cruzada y sesgo-varianza",       6, [("concept:ml-clasico", True)]),
                ],
            },
            {
                "id": "skill:visualizacion",
                "name": "Visualización de Datos",
                "description": "Gráficos y dashboards para comunicar insights",
                "concepts": [
                    ("concept:graficos-basicos","Gráficos y Tablas",               "Matplotlib, seaborn y principios de visualización",   4, []),
                    ("concept:dashboards",     "Dashboards Interactivos",          "Plotly, Streamlit y storytelling visual",              6, [("concept:graficos-basicos", False)]),
                ],
            },
        ],
    },
    {
        "id": "domain:ing-datos",
        "name": "Ingeniería de Datos",
        "description": "Pipelines ETL/ELT, streaming y almacenamiento de datos a escala",
        "category": "Núcleo tecnológico",
        "objective": ("obj:ing-datos", "Dominar Ingeniería de Datos"),
        "skills": [
            {
                "id": "skill:pipelines-etl",
                "name": "Pipelines ETL/ELT",
                "description": "Extracción, transformación y carga de datos",
                "concepts": [
                    ("concept:etl-fundamentos", "Extracción y Transformación",     "ETL vs ELT, transformaciones SQL y dbt",              6, []),
                    ("concept:orquestacion-datos","Orquestación de Pipelines",     "Apache Airflow, Prefect y DAGs",                      7, [("concept:etl-fundamentos", True)]),
                ],
            },
            {
                "id": "skill:streaming",
                "name": "Streaming de Datos",
                "description": "Procesamiento de datos en tiempo real",
                "concepts": [
                    ("concept:kafka-fundamentos","Fundamentos de Kafka",           "Topics, particiones, brokers y garantías de entrega", 7, []),
                    ("concept:kafka-consumers", "Productores y Consumidores",      "Consumer groups, offsets y patrones de consumo",      7, [("concept:kafka-fundamentos", True)]),
                ],
            },
            {
                "id": "skill:almacenamiento-datos",
                "name": "Almacenamiento de Datos",
                "description": "Data lakes, warehouses y arquitecturas modernas",
                "concepts": [
                    ("concept:data-lakes",     "Data Lakes y S3",                 "Organización de lagos de datos, Parquet y particionado",6,[]),
                    ("concept:data-warehouse", "Data Warehousing",                "Snowflake, BigQuery, modelos estrella y snowflake",   7, [("concept:data-lakes", False)]),
                ],
            },
        ],
    },

    # ─────────────────────────────────────────────────────────────────────────
    # 2. INFRAESTRUCTURA Y ESCALABILIDAD
    # ─────────────────────────────────────────────────────────────────────────
    {
        "id": "domain:cloud",
        "name": "Cloud Computing",
        "description": "AWS, GCP, Azure, serverless y arquitecturas distribuidas en la nube",
        "category": "Infraestructura y escalabilidad",
        "objective": ("obj:cloud", "Dominar Cloud Computing"),
        "skills": [
            {
                "id": "skill:aws-core",
                "name": "AWS Core",
                "description": "Servicios fundamentales de Amazon Web Services",
                "concepts": [
                    ("concept:aws-servicios",  "Servicios Fundamentales AWS",      "EC2, S3, RDS, VPC y el modelo de responsabilidad",   6, []),
                    ("concept:aws-iam",        "IAM y Seguridad AWS",              "Roles, políticas, least-privilege y SCPs",            6, [("concept:aws-servicios", False)]),
                ],
            },
            {
                "id": "skill:serverless",
                "name": "Serverless",
                "description": "Computación sin gestión de servidores",
                "concepts": [
                    ("concept:lambda-edge",    "Funciones Lambda y Edge",          "AWS Lambda, cold starts, triggers y límites",         5, [("concept:aws-servicios", False)]),
                    ("concept:event-driven-cloud","Arquitectura Event-Driven Cloud","EventBridge, SNS, SQS y patrones serverless",        7, [("concept:lambda-edge", False)]),
                ],
            },
            {
                "id": "skill:arq-distribuida",
                "name": "Arquitectura Distribuida",
                "description": "Sistemas de alta disponibilidad y tolerancia a fallos",
                "concepts": [
                    ("concept:alta-disponibilidad","Alta Disponibilidad y Escalado","Auto Scaling, load balancers y multi-AZ",            7, [("concept:aws-servicios", False)]),
                    ("concept:tolerancia-fallos","Tolerancia a Fallos",            "Circuit breakers, retries, idempotencia y caos",      7, [("concept:alta-disponibilidad", False)]),
                ],
            },
        ],
    },
    {
        "id": "domain:ciberseguridad",
        "name": "Ciberseguridad",
        "description": "Seguridad de aplicaciones, redes y pentesting básico",
        "category": "Infraestructura y escalabilidad",
        "objective": ("obj:ciberseguridad", "Dominar Ciberseguridad"),
        "skills": [
            {
                "id": "skill:seg-aplicaciones",
                "name": "Seguridad de Aplicaciones",
                "description": "OWASP, autenticación segura y defensa en profundidad",
                "concepts": [
                    ("concept:owasp-top10",    "OWASP Top 10",                     "Inyecciones, XSS, CSRF y las 10 vulnerabilidades más críticas",6,[]),
                    ("concept:auth-segura",    "Autenticación Segura",             "MFA, almacenamiento de credenciales y gestión de sesiones",6,[("concept:owasp-top10",False)]),
                ],
            },
            {
                "id": "skill:seg-redes",
                "name": "Seguridad de Redes",
                "description": "Protocolos, criptografía y perímetros de red",
                "concepts": [
                    ("concept:protocolos-cripto","Protocolos y Criptografía",      "TLS, PKI, hashing y cifrado simétrico/asimétrico",    5, []),
                    ("concept:firewalls-vpn",   "Firewalls y VPNs",               "Reglas de firewall, VPN site-to-site y zero trust",   6, [("concept:protocolos-cripto",False)]),
                ],
            },
            {
                "id": "skill:pentesting",
                "name": "Pentesting Básico",
                "description": "Reconocimiento, enumeración y explotación ética",
                "concepts": [
                    ("concept:recon-enum",     "Reconocimiento y Enumeración",     "Nmap, OSINT y mapeo de superficies de ataque",        7, [("concept:owasp-top10", False)]),
                    ("concept:explotacion",    "Explotación de Vulnerabilidades",  "Metasploit, SQLi manual y análisis de CVEs",          8, [("concept:recon-enum", True), ("concept:owasp-top10", True)]),
                ],
            },
        ],
    },
    {
        "id": "domain:devops",
        "name": "DevOps y Platform Engineering",
        "description": "CI/CD, containers, Kubernetes y observabilidad",
        "category": "Infraestructura y escalabilidad",
        "objective": ("obj:devops", "Dominar DevOps y Platform Engineering"),
        "skills": [
            {
                "id": "skill:cicd",
                "name": "CI/CD",
                "description": "Integración y despliegue continuos",
                "concepts": [
                    ("concept:ci-pipelines",   "Pipelines de Integración Continua","GitHub Actions, GitLab CI y estrategias de testing", 6, []),
                    ("concept:cd-deployment",  "Deployment Automatizado",          "Blue-green, canary, feature flags y rollback",        7, [("concept:ci-pipelines", True)]),
                ],
            },
            {
                "id": "skill:containers",
                "name": "Containers y Orquestación",
                "description": "Docker y Kubernetes para producción",
                "concepts": [
                    ("concept:docker",         "Docker Fundamentos",               "Imágenes, layers, volumes, networks y Compose",       5, []),
                    ("concept:kubernetes",     "Kubernetes Básico",                "Pods, Services, Deployments, ConfigMaps y Helm",      8, [("concept:docker", True)]),
                ],
            },
            {
                "id": "skill:observabilidad",
                "name": "Observabilidad",
                "description": "Logs, métricas, trazas y alertas en producción",
                "concepts": [
                    ("concept:logging-metricas","Logging y Métricas",              "Prometheus, Grafana, structured logging y SLOs",      6, []),
                    ("concept:tracing",        "Tracing Distribuido",              "OpenTelemetry, Jaeger y correlación de trazas",       7, [("concept:logging-metricas",False)]),
                ],
            },
        ],
    },

    # ─────────────────────────────────────────────────────────────────────────
    # 3. AUTOMATIZACIÓN E INTELIGENCIA APLICADA
    # ─────────────────────────────────────────────────────────────────────────
    {
        "id": "domain:automatizacion-ia",
        "name": "Automatización con IA",
        "description": "Agentes, workflows inteligentes e integración de APIs con IA",
        "category": "Automatización e inteligencia aplicada",
        "objective": ("obj:automatizacion-ia", "Dominar Automatización con IA"),
        "skills": [
            {
                "id": "skill:agentes-workflows",
                "name": "Agentes y Workflows IA",
                "description": "Diseño de sistemas autónomos con IA",
                "concepts": [
                    ("concept:diseno-agentes-ia","Diseño de Agentes IA",           "Loops ReAct, memoria, herramientas y evaluación",     7, [("concept:fundamentos-llm", False)]),
                    ("concept:workflows-multiagente","Workflows Multi-agente",     "Orquestación, handoffs y sistemas colaborativos",     8, [("concept:diseno-agentes-ia",True)]),
                ],
            },
            {
                "id": "skill:integracion-apis",
                "name": "Integración de APIs",
                "description": "Conexión de sistemas externos con automatizaciones inteligentes",
                "concepts": [
                    ("concept:apis-webhooks",  "APIs REST y Webhooks",             "Autenticación, paginación, retry y eventos push",     5, []),
                    ("concept:automatizacion-e2e","Automatización End-to-End",     "n8n, Make, Zapier y orquestación con código",         7, [("concept:apis-webhooks",False)]),
                ],
            },
        ],
    },
    {
        "id": "domain:sistemas-decision",
        "name": "Sistemas de Decisión",
        "description": "Heurísticas, scoring multi-criterio y optimización aplicada",
        "category": "Automatización e inteligencia aplicada",
        "objective": ("obj:sistemas-decision", "Dominar Sistemas de Decisión"),
        "skills": [
            {
                "id": "skill:scoring-heuristicas",
                "name": "Scoring y Heurísticas",
                "description": "Modelos de puntuación y reglas de decisión",
                "concepts": [
                    ("concept:scoring-multicriterio","Scoring Multi-criterio",     "Ponderación, normalización y composición de scores",  7, []),
                    ("concept:calibracion-decision","Calibración de Decisiones",   "Backtesting, A/B de reglas y mejora continua",        8, [("concept:scoring-multicriterio",False)]),
                ],
            },
            {
                "id": "skill:optimizacion",
                "name": "Optimización",
                "description": "Algoritmos de búsqueda y optimización combinatoria",
                "concepts": [
                    ("concept:algoritmos-opt",  "Algoritmos de Optimización",      "Gradient descent, hill climbing y búsqueda local",    7, []),
                    ("concept:busqueda-exploracion","Búsqueda y Exploración",      "BFS, DFS, A* y algoritmos genéticos básicos",         7, [("concept:algoritmos-opt",False)]),
                ],
            },
        ],
    },

    # ─────────────────────────────────────────────────────────────────────────
    # 4. NEGOCIO Y CREACIÓN DE VALOR
    # ─────────────────────────────────────────────────────────────────────────
    {
        "id": "domain:producto",
        "name": "Producto (Product Thinking)",
        "description": "Diseño de soluciones, user journeys y priorización estratégica",
        "category": "Negocio y creación de valor",
        "objective": ("obj:producto", "Dominar Product Thinking"),
        "skills": [
            {
                "id": "skill:diseno-producto",
                "name": "Diseño de Producto",
                "description": "Research, síntesis y prototipos de producto",
                "concepts": [
                    ("concept:user-research",  "User Research y Entrevistas",      "Jobs-to-be-done, entrevistas y síntesis de insights",  5, []),
                    ("concept:user-journeys",  "User Journeys y Wireframes",       "Mapas de viaje, wireframes y validación rápida",       6, [("concept:user-research",False)]),
                ],
            },
            {
                "id": "skill:priorizacion",
                "name": "Priorización y Roadmap",
                "description": "Frameworks de priorización y planificación estratégica",
                "concepts": [
                    ("concept:frameworks-priorizacion","Frameworks de Priorización","RICE, ICE, MoSCoW y effort/impact matrix",           6, []),
                    ("concept:okrs-roadmap",   "OKRs y Roadmaps",                  "Definición de OKRs, roadmaps trimestrales y now/next/later",6,[("concept:frameworks-priorizacion",False)]),
                ],
            },
        ],
    },
    {
        "id": "domain:analisis-negocio",
        "name": "Análisis de Negocio",
        "description": "Métricas, funnels y experimentación para decisiones basadas en datos",
        "category": "Negocio y creación de valor",
        "objective": ("obj:analisis-negocio", "Dominar Análisis de Negocio"),
        "skills": [
            {
                "id": "skill:metricas-kpis",
                "name": "Métricas y KPIs",
                "description": "North star metric, KPIs y funnels de conversión",
                "concepts": [
                    ("concept:north-star",     "North Star Metric y KPIs",         "Árbol de métricas, leading/lagging indicators y NPS",  5, []),
                    ("concept:funnels",        "Funnels de Conversión",            "AARRR, análisis de cohortes y churn",                  6, [("concept:north-star",False)]),
                ],
            },
            {
                "id": "skill:experimentacion",
                "name": "Experimentación",
                "description": "Diseño de experimentos y análisis de resultados",
                "concepts": [
                    ("concept:ab-testing",     "Diseño de Experimentos A/B",       "Hipótesis, tamaño muestral, significancia y poder",    6, [("concept:estadistica-descriptiva",False)]),
                    ("concept:analisis-experimentos","Análisis de Resultados",     "p-valores, intervalos de confianza y decisión",        7, [("concept:ab-testing",True)]),
                ],
            },
        ],
    },
    {
        "id": "domain:finanzas",
        "name": "Finanzas",
        "description": "Flujo de caja, inversión, modelos de negocio y unit economics",
        "category": "Negocio y creación de valor",
        "objective": ("obj:finanzas", "Dominar Finanzas Aplicadas"),
        "skills": [
            {
                "id": "skill:finanzas-personales",
                "name": "Finanzas Personales",
                "description": "Presupuesto, ahorro e inversión personal",
                "concepts": [
                    ("concept:flujo-caja",     "Flujo de Caja y Presupuesto",      "Income statement personal, presupuesto 50/30/20",      4, []),
                    ("concept:inversion-portafolio","Inversión y Portafolio",      "ETFs, diversificación, interés compuesto y riesgo",    6, [("concept:flujo-caja",False)]),
                ],
            },
            {
                "id": "skill:finanzas-empresariales",
                "name": "Finanzas Empresariales",
                "description": "Modelos de negocio y métricas financieras SaaS",
                "concepts": [
                    ("concept:modelos-negocio","Modelos de Negocio y Revenue",    "SaaS, marketplace, freemium y sus métricas clave",     6, []),
                    ("concept:unit-economics", "Unit Economics",                   "CAC, LTV, payback period y LTV/CAC ratio",             7, [("concept:modelos-negocio",False)]),
                ],
            },
        ],
    },

    # ─────────────────────────────────────────────────────────────────────────
    # 5. COMUNICACIÓN Y LEVERAGE
    # ─────────────────────────────────────────────────────────────────────────
    {
        "id": "domain:comunicacion-escrita",
        "name": "Comunicación Escrita",
        "description": "Claridad, síntesis y storytelling para multiplicar el impacto técnico",
        "category": "Comunicación y leverage",
        "objective": ("obj:comunicacion-escrita", "Dominar Comunicación Escrita"),
        "skills": [
            {
                "id": "skill:escritura-tecnica",
                "name": "Escritura Técnica",
                "description": "Documentación clara y comunicación técnica efectiva",
                "concepts": [
                    ("concept:claridad-concision","Claridad y Concisión",          "Pirámide invertida, oraciones activas y edición",      4, []),
                    ("concept:doc-tecnica",    "Documentación Técnica Efectiva",   "READMEs, ADRs, runbooks y diagramas C4",               5, [("concept:claridad-concision",False)]),
                ],
            },
            {
                "id": "skill:storytelling",
                "name": "Storytelling con Datos",
                "description": "Narrativa y presentaciones de alto impacto",
                "concepts": [
                    ("concept:narrativa-datos", "Narrativa con Datos",             "Estructura SCR, insight → acción y visualización narrativa",5,[]),
                    ("concept:presentaciones",  "Presentaciones de Alto Impacto",  "Diseño de slides, apertura en gancho y gestión del tiempo",6,[("concept:narrativa-datos",False)]),
                ],
            },
        ],
    },
    {
        "id": "domain:pensamiento-critico",
        "name": "Pensamiento Crítico",
        "description": "Toma de decisiones, modelos mentales y análisis de problemas complejos",
        "category": "Comunicación y leverage",
        "objective": ("obj:pensamiento-critico", "Dominar Pensamiento Crítico"),
        "skills": [
            {
                "id": "skill:toma-decisiones",
                "name": "Toma de Decisiones",
                "description": "Modelos mentales y sesgos cognitivos",
                "concepts": [
                    ("concept:modelos-mentales","Modelos Mentales",                "Inversión, primeros principios, segunda orden y mapas",5, []),
                    ("concept:sesgos-cognitivos","Sesgos Cognitivos",              "Confirmation bias, sunk cost, disponibilidad y remediación",5,[]),
                ],
            },
            {
                "id": "skill:analisis-problemas",
                "name": "Análisis de Problemas",
                "description": "Descomposición sistemática y pensamiento sistémico",
                "concepts": [
                    ("concept:descomposicion",  "Descomposición de Problemas",     "MECE, árboles de problemas e issue trees",             5, []),
                    ("concept:pensamiento-sistemico","Pensamiento Sistémico",      "Bucles de retroalimentación, stocks, flujos y emergencia",6,[("concept:descomposicion",False)]),
                ],
            },
        ],
    },
    {
        "id": "domain:ingles-profesional",
        "name": "Inglés Profesional",
        "description": "Lectura técnica y comunicación global en inglés",
        "category": "Comunicación y leverage",
        "objective": ("obj:ingles-profesional", "Dominar Inglés Profesional Técnico"),
        "skills": [
            {
                "id": "skill:lectura-tecnica-en",
                "name": "Lectura Técnica en Inglés",
                "description": "Comprensión de documentación y artículos técnicos",
                "concepts": [
                    ("concept:vocabulario-tecnico-en","Vocabulario Técnico",       "Términos clave de ingeniería, producto e IA en inglés",4, []),
                    ("concept:comprension-docs-en","Comprensión de Documentación", "Estrategias de lectura rápida para docs técnicas",     5, [("concept:vocabulario-tecnico-en",False)]),
                ],
            },
            {
                "id": "skill:comunicacion-global",
                "name": "Comunicación Global",
                "description": "Escritura y comunicación oral técnica en inglés",
                "concepts": [
                    ("concept:escritura-profesional-en","Escritura Profesional",   "Emails, PRDs, comentarios de código y Slack en inglés",5,[("concept:vocabulario-tecnico-en",False)]),
                    ("concept:comunicacion-verbal-en","Comunicación Verbal Técnica","Stand-ups, demos y presentaciones técnicas en inglés",6,[("concept:escritura-profesional-en",False)]),
                ],
            },
        ],
    },

    # ─────────────────────────────────────────────────────────────────────────
    # 6. META-APRENDIZAJE
    # ─────────────────────────────────────────────────────────────────────────
    {
        "id": "domain:meta-aprendizaje",
        "name": "Aprender a Aprender",
        "description": "Técnicas de memoria, active recall, chunking y gestión de energía",
        "category": "Meta-aprendizaje",
        "objective": ("obj:meta-aprendizaje", "Dominar Meta-aprendizaje"),
        "skills": [
            {
                "id": "skill:tecnicas-memoria",
                "name": "Técnicas de Memoria",
                "description": "Spaced repetition, active recall e interleaving",
                "concepts": [
                    ("concept:spaced-repetition","Spaced Repetition",              "Curva de Ebbinghaus, SM-2 y sistemas de repaso espaciado",4,[]),
                    ("concept:active-recall",   "Active Recall",
                                                                                    "Flashcards, self-testing y el efecto test",           4, []),
                    ("concept:interleaving",    "Interleaving y Chunking",         "Práctica intercalada, chunking y esquemas mentales",   5, [("concept:active-recall",False)]),
                ],
            },
            {
                "id": "skill:gestion-tiempo-energia",
                "name": "Gestión del Tiempo y Energía",
                "description": "Deep work, enfoque y eliminación de fricción",
                "concepts": [
                    ("concept:deep-work",       "Deep Work y Enfoque",             "Bloques de tiempo, Pomodoro y gestión de distracciones",5,[]),
                    ("concept:eliminacion-friccion","Eliminación de Fricción",     "Diseño de entorno, rituales y sistemas de hábitos",    4, []),
                ],
            },
        ],
    },

    # ─────────────────────────────────────────────────────────────────────────
    # 7. DOMINIOS EMERGENTES
    # ─────────────────────────────────────────────────────────────────────────
    {
        "id": "domain:neurociencia-aplicada",
        "name": "Neurociencia Aplicada",
        "description": "Cómo aprende el cerebro: neuroplasticidad, memoria y atención",
        "category": "Dominios emergentes",
        "objective": ("obj:neurociencia", "Comprender Neurociencia Aplicada al Aprendizaje"),
        "skills": [
            {
                "id": "skill:ciencia-aprendizaje",
                "name": "Ciencia del Aprendizaje",
                "description": "Bases neurocientíficas del aprendizaje y la memoria",
                "concepts": [
                    ("concept:neuroplasticidad","Neuroplasticidad",                "Sinapsis, LTP y cómo el aprendizaje cambia el cerebro",5, []),
                    ("concept:memoria-consolidacion","Memoria y Consolidación",    "Memoria de trabajo, hipocampo y consolidación durante el sueño",6,[("concept:neuroplasticidad",False)]),
                ],
            },
        ],
    },
    {
        "id": "domain:biohacking",
        "name": "Biohacking y Salud Cognitiva",
        "description": "Sueño, nutrición y ejercicio para maximizar el rendimiento mental",
        "category": "Dominios emergentes",
        "objective": ("obj:biohacking", "Optimizar Salud Cognitiva y Rendimiento Mental"),
        "skills": [
            {
                "id": "skill:rendimiento-mental",
                "name": "Rendimiento Mental",
                "description": "Palancas biológicas del rendimiento cognitivo",
                "concepts": [
                    ("concept:sueno-recuperacion","Sueño y Recuperación Cognitiva","Fases del sueño, higiene del sueño y consolidación de memoria",4,[]),
                    ("concept:nutricion-cerebro","Nutrición para el Cerebro",      "Glucosa, omega-3, micronutrientes y ayuno intermitente",4,[]),
                    ("concept:ejercicio-cognicion","Ejercicio y Cognición",        "BDNF, tipos de ejercicio y ventana de aprendizaje",    4, []),
                ],
            },
        ],
    },
]


# ─── Helpers ───────────────────────────────────────────────────────────────────

def _difficulty(base_credits: int) -> float:
    return round((base_credits - 4) / 10 + 0.2, 2)


def _lesson_minutes(base_credits: int) -> int:
    return 20 + (base_credits - 4) * 5


def _quiz_minutes(base_credits: int) -> int:
    return 10 + (base_credits - 4) * 2


async def _node(label: str, props: dict) -> None:
    nid = props["id"]
    await run_write(
        f"MERGE (n:`{label}` {{id: $id}}) SET n += $props",
        {"id": nid, "props": props},
    )


async def _rel(fid: str, fl: str, tid: str, tl: str, rtype: str, rprops: dict | None = None) -> None:
    await run_write(
        f"""
        MATCH (a:`{fl}` {{id: $fid}})
        MATCH (b:`{tl}` {{id: $tid}})
        MERGE (a)-[r:`{rtype}`]->(b)
        SET r += $rp
        """,
        {"fid": fid, "tid": tid, "rp": rprops or {}},
    )


# ─── Seed ──────────────────────────────────────────────────────────────────────

async def seed() -> None:
    reset = "--reset" in sys.argv
    await connect()
    await ensure_learning_constraints()

    if reset:
        print("⚠  Resetting learning graph...")
        for label in ("LUnit", "LConcept", "LSkill", "LDomain", "LObjective"):
            await run_write(f"MATCH (n:`{label}`) DETACH DELETE n", {})
        print("   Done — all learning nodes removed.\n")

    total_domains = total_concepts = total_units = 0

    for domain in DOMAINS:
        did = domain["id"]
        await _node("LDomain", {
            "id": did,
            "name": domain["name"],
            "description": domain["description"],
            "category": domain["category"],
        })

        all_concept_ids: list[str] = []

        for skill in domain["skills"]:
            sid = skill["id"]
            await _node("LSkill", {
                "id": sid,
                "name": skill["name"],
                "description": skill["description"],
            })
            await _rel(did, "LDomain", sid, "LSkill", "HAS_SKILL")

            for (cid, cname, cdesc, credits, deps) in skill["concepts"]:
                await _node("LConcept", {
                    "id": cid,
                    "name": cname,
                    "description": cdesc,
                    "base_credits": float(credits),
                })
                await _rel(sid, "LSkill", cid, "LConcept", "HAS_CONCEPT")
                all_concept_ids.append(cid)
                total_concepts += 1

                diff = _difficulty(credits)

                # Lesson unit
                lesson_id = f"unit:{cid.removeprefix('concept:')}-lesson"
                await _node("LUnit", {
                    "id": lesson_id,
                    "concept_id": cid,
                    "title": f"Lección: {cname}",
                    "type": "lesson",
                    "difficulty": diff,
                    "est_minutes": _lesson_minutes(credits),
                    "base_credits": 1.0,
                })
                await _rel(cid, "LConcept", lesson_id, "LUnit", "HAS_UNIT")
                total_units += 1

                # Quiz unit
                quiz_id = f"unit:{cid.removeprefix('concept:')}-quiz"
                await _node("LUnit", {
                    "id": quiz_id,
                    "concept_id": cid,
                    "title": f"Quiz: {cname}",
                    "type": "quiz",
                    "difficulty": round(diff + 0.05, 2),
                    "est_minutes": _quiz_minutes(credits),
                    "base_credits": 1.0,
                })
                await _rel(cid, "LConcept", quiz_id, "LUnit", "HAS_UNIT")
                total_units += 1

                # Prerequisites
                for (dep_cid, hard) in deps:
                    await _rel(cid, "LConcept", dep_cid, "LConcept", "DEPENDS_ON", {"hard": hard, "weight": 1.0 if hard else 0.5})

        # Objective for this domain
        obj_id, obj_name = domain["objective"]
        await _node("LObjective", {
            "id": obj_id,
            "domain_id": did,
            "name": obj_name,
            "description": f"Objetivo de aprendizaje del dominio: {domain['name']}",
        })
        for cid in all_concept_ids:
            await _rel(obj_id, "LObjective", cid, "LConcept", "REQUIRES")

        total_domains += 1
        print(f"  ✓  {domain['name']}  ({len(all_concept_ids)} conceptos, {len(all_concept_ids)*2} unidades)")

    print()
    print(f"Seed completo: {total_domains} dominios · {total_concepts} conceptos · {total_units} unidades")
    print()
    print("Ejemplo de onboarding:")
    print('  POST /learning/onboarding  {"text": "Quiero aprender sobre agentes autónomos con IA, soy desarrollador backend intermedio, tengo 2h/día y 45 días"}')
    print('  POST /learning/onboarding  {"text": "Necesito mejorar mis métricas de negocio y A/B testing para mi startup, 1h/día"}')
    print('  POST /learning/onboarding  {"text": "Quiero dominar Kubernetes y CI/CD para mi equipo de plataforma"}')

    await disconnect()


if __name__ == "__main__":
    asyncio.run(seed())
