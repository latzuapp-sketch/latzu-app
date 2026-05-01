# Latzu Backend — Documentación Profunda

## Visión general

El backend está dividido en **dos servicios FastAPI independientes**, ambos exponiendo una API GraphQL construida con **Strawberry** y compartiendo una única base de datos **Neo4j**.

```
latzu/
├── core/               ← Capa compartida: config, DB, logging
├── apps/
│   ├── api/            ← Entity API  (puerto 8000)
│   └── ai/             ← AI Service  (puerto 8001)
```

Ambos servicios importan desde `core/` y hablan con Neo4j a través del mismo driver async. La única diferencia es que el AI Service además crea un índice vectorial en Neo4j para búsqueda semántica.

---

## Capa compartida (`core/`)

### `core/config.py`

Configuración centralizada usando **Pydantic Settings** con `@lru_cache` para que solo se lea el `.env` una vez.

| Variable | Valor por defecto | Uso |
|---|---|---|
| `neo4j_uri` | `bolt://localhost:7687` | Conexión a Neo4j |
| `gemini_api_key` | *(requerido)* | API de Google AI |
| `ai_model_name` | `gemini-2.0-flash` | Modelo de chat/extracción |
| `embedding_model` | `models/text-embedding-004` | Embeddings vectoriales |
| `embedding_dimension` | `768` | Dimensión del índice vectorial |
| `api_port` / `ai_port` | `8000` / `8001` | Puertos de los servicios |

Tiene un flag especial `use_vertex_ai` que se activa si se provee `vertex_ai_project`, permitiendo cambiar de la Gemini API pública a Vertex AI sin tocar código.

---

### `core/db.py`

Driver Neo4j async singleton compartido por ambos servicios. Diseñado para funcionar con **Neo4j Aura free tier** (conexiones limitadas e idle sockets que se cierran).

**Características clave:**

- **Pool limitado a 10 conexiones** (`max_connection_pool_size=10`)
- **Liveness check cada 30s** para detectar conexiones muertas antes de usarlas
- **Retry automático** en `SessionExpired` / `ServiceUnavailable` — ambas funciones `run_query` y `run_write` reintentan una vez antes de propagar el error

```python
# Patrón de retry
for attempt in range(2):
    try:
        async with get_session() as session:
            ...
    except (SessionExpired, ServiceUnavailable) as exc:
        if attempt == 0:
            continue  # reintenta
        raise
```

**Dos funciones principales:**

- `run_query(cypher, params)` → lee, devuelve `list[dict]`
- `run_write(cypher, params)` → escribe dentro de una transacción explícita

**Constraints e índices creados al inicio** (`ensure_constraints()`):

| Constraint/Índice | Nodo | Campo |
|---|---|---|
| UNIQUE constraint | `EntityType` | `name` |
| Index | `EntityInstance` | `entity_type` |
| UNIQUE constraint | `User` | `email` |
| UNIQUE constraint | `ChatSession` | `session_id` |
| Index | `KnowledgeNode` | `type` |

---

## Entity API (`apps/api/` — puerto 8000)

### Propósito

Sistema de **gestión de esquemas dinámicos**. Permite definir tipos de entidad en runtime (sin migraciones de base de datos) y crear instancias de esos tipos. Es el equivalente a un ORM dinámico sobre Neo4j.

### Inicio (`apps/api/main.py`)

```
Lifespan: connect() → ensure_constraints() → [yield] → disconnect()
```

Monta GraphQL en `/graphql` y un router REST en `/api` para autenticación.

---

### Modelo de datos en Neo4j

```
(:EntityType {name, description, properties (JSON), created_at, updated_at})

(:EntityInstance:NombreDelTipo {id, entity_type, properties (JSON), created_at, updated_at})
```

Los `EntityInstance` tienen **dos labels**: el label genérico `EntityInstance` y el nombre del tipo como segundo label. Esto permite queries Cypher eficientes del tipo `MATCH (n:Curso)` sin filtros adicionales.

El segundo label se agrega usando **interpolación con backtick-escape** (las labels de Neo4j no se pueden parametrizar):
```python
safe_label = input.entity_type.replace("`", "``")
f"CREATE (e:EntityInstance:`{safe_label}` ...)"
```

Las `properties` se serializan como JSON string en Neo4j y se deserializan al leer.

---

### GraphQL — Entity API

#### Queries

| Query | Descripción |
|---|---|
| `entityTypes` | Lista todos los tipos definidos |
| `entityType(name)` | Un tipo específico |
| `entities(entityType?, skip, limit)` | Instancias con paginación |
| `entity(id)` | Una instancia por ID |
| `entityRelationships(id, direction?)` | Relaciones de una instancia (incoming/outgoing/ambas) |

Las relaciones devuelven `from_entity_type` y `to_entity_type` denormalizados para evitar queries adicionales en el cliente.

#### Mutations

| Mutation | Acción |
|---|---|
| `createEntityType(input)` | Define un nuevo tipo con propiedades tipadas |
| `updateEntityType(name, input)` | Actualiza descripción o propiedades |
| `deleteEntityType(name)` | Elimina el tipo (falla si hay instancias) |
| `createEntity(input)` | Crea una instancia, valida que el tipo exista |
| `updateEntity(id, input)` | Merge de propiedades (no reemplaza, combina) |
| `deleteEntity(id)` | DETACH DELETE (elimina también sus relaciones) |
| `createEntityRelationship(from, to, type)` | Crea relación `MERGE` entre instancias |
| `deleteEntityRelationship(from, to, type)` | Elimina una relación específica |

Los tipos de relación se normalizan automáticamente a `UPPER_SNAKE_CASE`.

---

### Auth REST (`apps/api/routers/auth.py`)

Router REST que complementa GraphQL y es consumido directamente por **NextAuth.js**.

| Endpoint | Método | Descripción |
|---|---|---|
| `/api/auth/login` | POST | Login con email+password. Auto-crea usuario en primer login (demo). |
| `/api/auth/sync` | POST | Upsert de usuario OAuth (Google). Llamado desde el callback de NextAuth. |
| `/api/users/{id}/profile-type` | GET | Devuelve el profileType del usuario (para refresh de JWT). |
| `/api/users/{id}/onboarding` | PUT | Guarda respuestas del onboarding (profileType, experience, interests, goals). |

Los usuarios se guardan en nodos `(:User)` en Neo4j. Las contraseñas usan SHA-256 (válido para demo; en producción se usaría bcrypt).

El `tenant_id` se deriva automáticamente del dominio del email (ej: `julio@empresa.com` → tenant `empresa`).

---

## AI Service (`apps/ai/` — puerto 8001)

### Propósito

Tres capacidades principales:
1. **Chat conversacional** con RAG (Retrieval-Augmented Generation) sobre el grafo de conocimiento
2. **Extracción de conocimiento** de texto libre → grafo estructurado en Neo4j
3. **Procesamiento de YouTube** → transcript → grafo de conocimiento

### Inicio (`apps/ai/main.py`)

```
Lifespan: connect() → ensure_constraints() → ensure_vector_index() → [yield] → disconnect()
```

Adicionalmente crea el índice vectorial de Neo4j para embeddings.

---

## Servicio de Gemini (`apps/ai/services/gemini.py`)

Wrapper unificado para todas las llamadas a Google Gemini. Tres funciones públicas:

### `generate(prompt, ...)` 
Genera texto simple. Usa `asyncio.to_thread` para no bloquear el event loop (la SDK de Google es síncrona).

### `generate_json(prompt, ...)`
Genera y parsea JSON. Maneja automáticamente los code fences de markdown que Gemini a veces incluye en las respuestas:
```python
clean = re.sub(r"^```(?:json)?\s*", "", raw.strip())
clean = re.sub(r"\s*```$", "", clean)
```

### `chat_turn(history, user_message, ...)`
Envía un turno conversacional con historial completo. Convierte el historial al formato de Gemini (`{role, parts: [content]}`).

### Cache de modelos
Los modelos se cachean por tupla `(model_name, system_instruction, temperature, max_tokens)` para no recrear el objeto en cada request:
```python
_model_cache: dict[tuple, genai.GenerativeModel] = {}
```

---

## Servicio de Embeddings (`apps/ai/services/embeddings.py`)

### `embed_text(text)` 
Genera un vector de 768 dimensiones. Soporta dos backends:
- **Gemini API** (`genai.embed_content`) — modo por defecto
- **Vertex AI** (`TextEmbeddingModel`) — se activa si `vertex_ai_project` está configurado

### `ensure_vector_index()`
Crea el índice vectorial de Neo4j al iniciar el servicio:
```cypher
CREATE VECTOR INDEX knowledge_embeddings IF NOT EXISTS
FOR (n:KnowledgeNode) ON (n.embedding)
OPTIONS {indexConfig: {`vector.dimensions`: 768, `vector.similarity_function`: 'cosine'}}
```

### `store_embedding(node_id, text)`
Calcula y persiste el embedding en el nodo `KnowledgeNode`.

### `vector_search(query, top_k, min_score)`
Búsqueda semántica: convierte la query a vector → llama `db.index.vector.queryNodes` → filtra por `min_score` → devuelve nodos ordenados por relevancia.

---

## Servicio de Chat (`apps/ai/services/chat.py`)

El servicio más complejo. Gestiona sesiones, historial, RAG y llamadas a Gemini.

### Flujo de `send_message`

El punto crítico de eficiencia es que **tres operaciones corren en paralelo** con `asyncio.gather`:

```python
history_msgs, (rag_context, sources), _ = await asyncio.gather(
    get_session_history(session_id),          # 1. Carga historial de Neo4j
    _build_rag_context(user_message),          # 2. Embedding + búsqueda vectorial
    _save_message(session_id, "user", msg),   # 3. Persiste el mensaje del usuario
)
```

Esto evita 3 round-trips secuenciales y reduce la latencia percibida significativamente.

### RAG Context Building
```python
async def _build_rag_context(query):
    results = await vector_search(query, top_k=5, min_score=0.65)
    # Formatea como markdown para Gemini
    context_parts = ["## Relevant Knowledge\n"]
    for r in results:
        context_parts.append(f"**{r['name']}** ({r['type']}): {r['content']} [score: {r['score']:.2f}]")
```

El contexto RAG se inyecta en el mensaje al modelo:
```
## Relevant Knowledge
**Nodo X** (Concept): descripción... [score: 0.89]
...

---

**User question:** pregunta del usuario
```

### Auto-título de sesión
Cuando es el primer mensaje de una sesión, el título se genera automáticamente truncando el mensaje a 60 caracteres. Solo se ejecuta si la sesión aún tiene el título por defecto `"New chat"`.

### System instruction fija
```
You are Latzu AI, a knowledgeable assistant with access to a rich knowledge graph.
When context is provided from the knowledge base, use it to give accurate, grounded answers.
Be concise, helpful, and cite specific knowledge nodes when relevant.
```

---

## Servicio de Extracción (`apps/ai/services/extraction.py`)

Convierte texto libre en un grafo de conocimiento estructurado.

### Tres estrategias de extracción

| Tipo | Cuándo | Nodos que genera | Relaciones ejemplo |
|---|---|---|---|
| `narrative` | Historias, diálogos, ficción | Character, Event, Place, Object | `PARTICIPATES_IN`, `CAUSED`, `FOLLOWED_BY` |
| `informative` | Manuales, guías, tutoriales | Concept, Principle, Step, Component | `REQUIRES`, `LEADS_TO`, `IS_A`, `PART_OF` |
| `universal` | Todo lo demás, noticias | Entity, Person, Place, Event | Predicados en SCREAMING_SNAKE_CASE |

### Flujo completo

```
Texto → classify_content() → estrategia → generate_json() → _parse_result() → save_extraction()
                                                                                     ↓
                                                                            Neo4j + embeddings
```

1. **Clasificación**: Gemini decide el tipo con temperatura 0.1 (muy determinista). Usa solo los primeros 2000 chars.
2. **Extracción**: Prompt específico por tipo con temperatura 0.3. Pide 5-20 nodos y relaciones.
3. **Validación**: Solo se persisten relaciones cuyos `source_id` y `target_id` existen en el resultado.
4. **Persistencia**: `MERGE` en Neo4j (idempotente), luego `store_embedding` para cada nodo.

### Formato de prompt de extracción
Los prompts piden explícitamente IDs en formato slug (`"john_doe"`, `"battle_of_ice"`) para facilitar el merge en Neo4j.

---

## Servicio de YouTube (`apps/ai/services/youtube.py`)

Pipeline completo en 3 pasos:

```
URL de YouTube → video_id → YouTubeTranscriptApi → texto → extract_and_save()
```

- Soporta formatos: `?v=`, `/v/`, `youtu.be/`, `/embed/`
- El transcript se concatena en texto plano separado por espacios
- Se pasa a la extracción **sin hint** — la clasificación automática decide la estrategia
- El `source_ref` queda como `youtube:{video_id}`

---

## GraphQL — AI Service

### Queries

| Query | Descripción |
|---|---|
| `chatSessions` | Lista todas las sesiones, ordenadas por `updated_at DESC` con conteo de mensajes |
| `chatHistory(sessionId)` | Historial completo de mensajes de una sesión, ordenado por timestamp |

### Mutations

| Mutation | Descripción |
|---|---|
| `sendMessage(input)` | Mensaje con RAG opcional. Crea sesión si no hay `session_id`. |
| `deleteChatSession(sessionId)` | Elimina sesión y todos sus mensajes (`DETACH DELETE`) |
| `extractText(input)` | Extrae grafo de texto. Acepta `hint` para forzar estrategia. |
| `processYoutube(url)` | Pipeline completo YouTube → grafo |

---

## Modelo de datos completo en Neo4j

```
# Schema dinámico
(:EntityType {name, description, properties, created_at, updated_at})
(:EntityInstance:TipoEspecífico {id, entity_type, properties, created_at, updated_at})
(:EntityInstance)-[:CUALQUIER_RELACION]->(:EntityInstance)

# Grafo de conocimiento (extracción)
(:KnowledgeNode {id, name, type, content, source_ref, embedding, embedding_text, properties})
(:KnowledgeNode)-[:TIPO_RELACION]->(:KnowledgeNode)

# Chat
(:ChatSession {session_id, title, created_at, updated_at})
(:ChatSession)-[:HAS_MESSAGE]->(:ChatMessage {id, role, content, timestamp})

# Usuarios
(:User {id, email, name, password_hash, google_id, picture, provider, 
        tenant_id, role, profile_type, experience, interests, goals, 
        created_at, updated_at})
```

---

## Diagrama de arquitectura

```
Frontend (Next.js :3000)
        │
        ├──── Apollo Client ──────► Entity API (:8000/graphql)
        │                                │
        ├──── Apollo Client ──────► AI Service (:8001/graphql)
        │                                │
        └──── REST fetch ─────────► Entity API (:8000/api/auth/*)
                                         │
                                    ┌────┴────────────────────────────┐
                                    │           Neo4j                  │
                                    │  EntityType, EntityInstance      │
                                    │  ChatSession, ChatMessage        │
                                    │  KnowledgeNode (+ vector index)  │
                                    │  User                            │
                                    └──────────────────────────────────┘
                                    
AI Service ────► Google Gemini API (chat, extracción, embeddings)
```

---

## Decisiones de diseño notables

### Por qué dos servicios separados
- El Entity API es estático y determinista (CRUD puro)
- El AI Service tiene dependencias pesadas (Google AI SDK) y latencias variables
- Separación permite escalar independientemente

### Por qué `asyncio.to_thread` en Gemini
La SDK oficial de Google Generative AI es **síncrona**. Para no bloquear el event loop de FastAPI, todas las llamadas se envuelven con `asyncio.to_thread()`, ejecutándolas en el threadpool de Python sin afectar la concurrencia del servidor.

### Por qué JSON string para `properties` en Neo4j
Neo4j no tiene un tipo de dato "mapa anidado" arbitrario en propiedades de nodo. Para soportar esquemas dinámicos (cualquier estructura de propiedades), se serializa como string JSON y se deserializa en Python al leer.

### Por qué `MERGE` en lugar de `CREATE` para KnowledgeNodes
La extracción es idempotente: si el mismo texto se procesa dos veces, los nodos se actualizan en lugar de duplicarse. Crucial para poder re-procesar documentos.

### RAG con `min_score=0.65` (chat) vs `0.7` (búsqueda directa)
El chat usa un umbral más bajo para ser más inclusivo con el contexto; el embedding exacto de una pregunta conversacional puede divergir de nodos relevantes pero no idénticos.
