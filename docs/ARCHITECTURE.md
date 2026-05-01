# Latzu Platform — System Architecture

## Table of Contents

1. [Overview](#overview)
2. [Repository Layout](#repository-layout)
3. [Neo4j Data Model](#neo4j-data-model)
4. [Backend Services](#backend-services)
   - [Entity API (port 8000)](#entity-api-port-8000)
   - [AI Service (port 8001)](#ai-service-port-8001)
5. [Frontend (latzu-platform)](#frontend-latzu-platform)
6. [Environment Variables](#environment-variables)
7. [Starting the System](#starting-the-system)
8. [GraphQL Schema Reference](#graphql-schema-reference)
9. [Query & Mutation Examples](#query--mutation-examples)
10. [Frontend → Backend Contract](#frontend--backend-contract)
11. [Known Gaps](#known-gaps)

---

## Overview

Latzu is a knowledge-graph-powered AI learning platform. It has three moving parts:

```
Browser (Next.js :3000)
    │  Apollo Client (GraphQL)
    ├──▶  Entity API   (:8000/graphql)  — dynamic schema & CRUD
    └──▶  AI Service   (:8001/graphql)  — chat, RAG, extraction, YouTube
              │
         Neo4j graph database
              │
         Google Gemini API (embeddings + generation)
```

All backend communication is **GraphQL only**. There are no REST endpoints except `/health`.

---

## Repository Layout

```
latzu/
├── apps/
│   ├── api/                 # Entity API — port 8000
│   │   ├── main.py          # FastAPI app, CORS, GraphQL router mount
│   │   └── graphql/
│   │       ├── types.py     # Strawberry GQL types
│   │       ├── queries.py   # Query resolvers
│   │       └── mutations.py # Mutation resolvers
│   └── ai/                  # AI Service — port 8001
│       ├── main.py          # FastAPI app, vector index init
│       ├── graphql/
│       │   ├── types.py
│       │   ├── queries.py
│       │   └── mutations.py
│       ├── services/
│       │   ├── chat.py      # Session management + RAG + Gemini
│       │   ├── embeddings.py# Vector search (Neo4j + Gemini embed)
│       │   ├── extraction.py# Text → Knowledge Graph (classify→extract→save)
│       │   ├── gemini.py    # Gemini client wrapper (generate, generate_json, chat_turn)
│       │   └── youtube.py   # YouTube transcript → extraction pipeline
│       └── models/
│           ├── chat.py      # Pydantic models for chat
│           ├── extraction.py# Pydantic models + ContentType enum
│           └── youtube.py   # Pydantic models for YouTube
├── core/
│   ├── config.py            # Pydantic Settings (env vars, lru_cache)
│   ├── db.py                # Async Neo4j driver singleton, run_query/run_write
│   └── logging.py           # basicConfig + quiet loggers
├── tests/                   # pytest test suite (115 tests, all green)
├── docs/                    # This documentation
├── latzu-platform/          # Next.js 16 frontend (separate git repo)
├── pyproject.toml           # Poetry project (deps + pytest/ruff config)
└── .env.template            # Environment variable template
```

---

## Neo4j Data Model

Four node labels are used. All data lives in a single Neo4j database.

### `:EntityType`
Defines a dynamic schema (like a table definition).

| Property     | Type   | Description                          |
|-------------|--------|--------------------------------------|
| `name`       | String | **UNIQUE**. E.g. `"Person"`, `"Car"` |
| `description`| String | Human-readable description           |
| `properties` | String | JSON-encoded array of property defs  |
| `created_at` | String | ISO 8601 timestamp                   |
| `updated_at` | String | ISO 8601 timestamp                   |

### `:EntityInstance`
A record conforming to an `:EntityType`.

| Property      | Type   | Description                      |
|--------------|--------|----------------------------------|
| `id`          | String | UUID, unique per instance        |
| `entity_type` | String | Name of the parent `:EntityType` |
| `properties`  | String | JSON-encoded key/value bag       |
| `created_at`  | String | ISO 8601 timestamp               |
| `updated_at`  | String | ISO 8601 timestamp               |

### `:ChatSession`
A conversation thread.

| Property     | Type   | Description              |
|-------------|--------|--------------------------|
| `session_id` | String | **UNIQUE** UUID          |
| `title`      | String | Display title            |
| `created_at` | String | ISO 8601 timestamp       |
| `updated_at` | String | ISO 8601 (last message)  |

Relationship: `(ChatSession)-[:HAS_MESSAGE]->(ChatMessage)`

### `:ChatMessage`
A single turn in a conversation.

| Property    | Type   | Description                    |
|------------|--------|--------------------------------|
| `id`        | String | UUID                           |
| `role`      | String | `"user"` or `"assistant"`      |
| `content`   | String | Message text                   |
| `timestamp` | String | ISO 8601 timestamp             |

### `:KnowledgeNode`
A concept extracted from text or YouTube.

| Property        | Type     | Description                                |
|----------------|----------|--------------------------------------------|
| `id`            | String   | Short slug (e.g. `"python_lang"`)          |
| `name`          | String   | Display name                               |
| `type`          | String   | `Character`, `Concept`, `Event`, `Place`…  |
| `content`       | String   | 1–2 sentence description                   |
| `source_ref`    | String   | Origin (e.g. `"youtube:dQw4w9WgXcQ"`)      |
| `properties`    | String   | JSON-encoded extra properties              |
| `embedding`     | Float[]  | 768-dim vector (text-embedding-004)        |
| `embedding_text`| String   | Text used to generate the embedding        |

Relationships between `:KnowledgeNode` nodes use dynamic types (e.g. `PARTICIPATES_IN`, `CAUSED`, `IS_A`, `RELATED_TO`).

### Vector Index

```cypher
CREATE VECTOR INDEX knowledge_embeddings IF NOT EXISTS
FOR (n:KnowledgeNode) ON (n.embedding)
OPTIONS {indexConfig: {`vector.dimensions`: 768, `vector.similarity_function`: 'cosine'}}
```

---

## Backend Services

### Entity API (port 8000)

**File:** `apps/api/main.py`  
**GraphQL endpoint:** `http://localhost:8000/graphql`  
**Health check:** `GET http://localhost:8000/health`

Purpose: define custom entity schemas (`:EntityType`) and store/retrieve records (`:EntityInstance`). Think of it as a schema-less database API backed by Neo4j.

**Startup lifecycle:**
1. Connect to Neo4j (`core.db.connect`)
2. Create baseline constraints and indexes (`core.db.ensure_constraints`)
3. Mount GraphQL router at `/graphql`

**Key design choices:**
- Entity properties are stored as JSON strings in Neo4j and parsed on read
- No authentication — CORS is the only boundary
- Duplicate type names are rejected at the application layer (not just Neo4j constraints)

---

### AI Service (port 8001)

**File:** `apps/ai/main.py`  
**GraphQL endpoint:** `http://localhost:8001/graphql`  
**Health check:** `GET http://localhost:8001/health`

Purpose: all AI capabilities — chat with RAG, knowledge extraction, YouTube transcription.

**Startup lifecycle:**
1. Connect to Neo4j
2. Create baseline constraints and vector index (`ensure_vector_index`)
3. Mount GraphQL router at `/graphql`

#### Chat flow (`sendMessage`)

```
sendMessage(message, session_id?, use_rag?)
    │
    ├── get_or_create_session()     — find or create :ChatSession in Neo4j
    ├── get_session_history()       — load last 20 messages from Neo4j
    ├── _build_rag_context()        — vector_search() → embed query → cosine search
    │       └── returns "" if vector index not ready or score < 0.65
    ├── compose prompt              — prepend RAG context if available
    ├── chat_turn()                 — call Gemini GenerativeModel.start_chat()
    ├── _save_message(user)         — persist user message to Neo4j
    └── _save_message(assistant)    — persist Gemini reply to Neo4j
```

#### Extraction flow (`extractText`)

```
extractText(text, source_ref?, hint?)
    │
    ├── classify_content()          — if hint is None, ask Gemini to classify
    │       └── returns narrative | informative | universal
    ├── _run_extraction_prompt()    — call Gemini with strategy-specific prompt
    ├── _parse_result()             — build KnowledgeNode + KnowledgeRelationship objects
    └── save_extraction()
            ├── MERGE each :KnowledgeNode into Neo4j
            ├── store_embedding()   — generate + store 768-dim vector per node
            └── MERGE each relationship between nodes
```

#### YouTube flow (`processYoutube`)

```
processYoutube(url)
    │
    ├── _parse_video_id()           — regex extract video ID from URL
    ├── fetch_transcript()          — YouTubeTranscriptApi.get_transcript()
    └── extract_and_save()          — same as extractText pipeline above
```

#### Gemini client (`services/gemini.py`)

Three entry points:
- `generate(prompt, ...)` — single text response
- `generate_json(prompt, ...)` — response with markdown fence stripping + JSON parse
- `chat_turn(history, user_message, ...)` — multi-turn chat with history

---

## Frontend (latzu-platform)

**Tech stack:** Next.js 16 (App Router), React 19, TypeScript, Tailwind 4, shadcn/Radix UI, Zustand, Apollo Client, NextAuth (Google OAuth), Framer Motion.

**Directory layout:**

```
src/
├── app/
│   ├── (auth)/              # Login, register, onboarding
│   ├── (dashboard)/         # Dashboard, chat, knowledge, learn, settings
│   └── api/                 # Next.js API routes (auth, stream)
├── components/
│   ├── chat/                # ChatContainer, MessageBubble, ProactiveSuggestions
│   ├── dashboard/           # WidgetRenderer, AdaptiveCard
│   ├── layout/              # Header, Sidebar
│   ├── lessons/             # InteractiveLesson, ProgressTracker, QuizBlock
│   └── ui/                  # shadcn primitives (button, card, input, ...)
├── graphql/
│   ├── types.ts             # TypeScript interfaces matching GQL schema
│   ├── ai/operations.ts     # gql documents for AI Service
│   └── api/operations.ts    # gql documents for Entity API
├── hooks/
│   ├── useChat.ts           # Apollo mutation + Zustand integration
│   ├── useKnowledge.ts      # Apollo queries/mutations for knowledge graph
│   ├── useLessons.ts        # Static mock data (no backend for lessons yet)
│   └── useUserProfile.ts    # User profile state
├── lib/
│   ├── apollo.ts            # Two ApolloClient instances (aiClient, entityClient)
│   ├── auth.ts              # NextAuth config
│   ├── events.ts            # Event tracking helpers
│   └── utils.ts             # cn() and other utilities
├── stores/
│   ├── chatStore.ts         # Zustand: messages, sessions, streaming state
│   ├── userStore.ts         # Zustand: profile type, guest mode, progress
│   └── eventStore.ts        # Zustand: event tracking
└── types/
    ├── chat.ts              # Frontend chat types
    ├── user.ts              # User/profile types
    └── lesson.ts            # Lesson/learning path types
```

**State management pattern:**
- **Apollo InMemoryCache** — server data (chat sessions, extracted nodes, entity types)
- **Zustand** — UI state (current messages list, input value, streaming flag, user profile)

---

## Environment Variables

Create a `.env.local` file in `latzu-platform/` and a `.env` file at the repo root.

### Root `.env` (Python backends)

```bash
# Neo4j
NEO4J_URI=bolt://localhost:7687
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=your-password

# Google AI — choose one approach:
GEMINI_API_KEY=your-gemini-api-key
# OR Vertex AI:
# VERTEX_AI_PROJECT=your-gcp-project
# VERTEX_AI_LOCATION=us-central1

# Models
AI_MODEL_NAME=gemini-2.0-flash
EMBEDDING_MODEL=models/text-embedding-004
EMBEDDING_DIMENSION=768

# Ports
API_PORT=8000
AI_PORT=8001

# CORS — include the Next.js dev server
CORS_ORIGINS=http://localhost:3000,http://localhost:5173
```

### `latzu-platform/.env.local` (Next.js frontend)

```bash
# Apollo Client targets
NEXT_PUBLIC_API_URL=http://localhost:8000
NEXT_PUBLIC_AI_URL=http://localhost:8001

# NextAuth
NEXTAUTH_URL=http://localhost:3000
NEXTAUTH_SECRET=<openssl rand -base64 32>

# Google OAuth (from Google Cloud Console)
GOOGLE_CLIENT_ID=your-client-id.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=your-client-secret
```

---

## Starting the System

### 1. Neo4j

```bash
# Docker (recommended)
docker run -d \
  --name neo4j-latzu \
  -p 7474:7474 -p 7687:7687 \
  -e NEO4J_AUTH=neo4j/your-password \
  neo4j:5

# Browser UI: http://localhost:7474
```

### 2. Python backends

```bash
# Install dependencies (requires Python 3.12+, Poetry)
cd /path/to/latzu
poetry install

# Copy environment file
cp .env.template .env
# Edit .env with your Neo4j password and Gemini API key

# Terminal 1 — Entity API
poetry run uvicorn apps.api.main:app --reload --port 8000

# Terminal 2 — AI Service
poetry run uvicorn apps.ai.main:app --reload --port 8001
```

Without Poetry (user-space pip):
```bash
pip install --user --break-system-packages \
  fastapi uvicorn strawberry-graphql pydantic-settings \
  neo4j google-generativeai youtube-transcript-api httpx python-multipart

python3 -m uvicorn apps.api.main:app --reload --port 8000
python3 -m uvicorn apps.ai.main:app --reload --port 8001
```

### 3. Next.js frontend

```bash
cd latzu-platform
npm install
cp .env.local.example .env.local   # or create manually
npm run dev
# → http://localhost:3000
```

### 4. Running tests

```bash
cd /path/to/latzu
PATH="$HOME/.local/bin:$PATH" python3 -m pytest tests/ -v
# 115 tests, all green, no external connections needed
```

---

## GraphQL Schema Reference

### Entity API — full schema

```graphql
scalar JSON

type PropertyDefinition {
  name: String!
  type: String!
  required: Boolean!
  description: String!
}

input PropertyDefinitionInput {
  name: String!
  type: String = "string"
  required: Boolean = false
  description: String = ""
}

type EntityTypeGQL {
  name: String!
  description: String!
  properties: [PropertyDefinition!]!
  created_at: String
  updated_at: String
}

type EntityGQL {
  id: String!
  entity_type: String!
  properties: JSON!
  created_at: String
  updated_at: String
}

type EntityList {
  items: [EntityGQL!]!
  total: Int!
  skip: Int!
  limit: Int!
}

type DeleteResult {
  success: Boolean!
  message: String!
}

input CreateEntityTypeInput {
  name: String!
  description: String = ""
  properties: [PropertyDefinitionInput!] = []
}

input UpdateEntityTypeInput {
  description: String
  properties: [PropertyDefinitionInput!]
}

input CreateEntityInput {
  entity_type: String!
  properties: JSON = {}
}

input UpdateEntityInput {
  properties: JSON!
}

type Query {
  entityTypes: [EntityTypeGQL!]!
  entityType(name: String!): EntityTypeGQL
  entities(entity_type: String, skip: Int = 0, limit: Int = 50): EntityList!
  entity(id: String!): EntityGQL
}

type Mutation {
  createEntityType(input: CreateEntityTypeInput!): EntityTypeGQL!
  updateEntityType(name: String!, input: UpdateEntityTypeInput!): EntityTypeGQL!
  deleteEntityType(name: String!): DeleteResult!
  createEntity(input: CreateEntityInput!): EntityGQL!
  updateEntity(id: String!, input: UpdateEntityInput!): EntityGQL!
  deleteEntity(id: String!): DeleteResult!
}
```

### AI Service — full schema

```graphql
scalar JSON

type ChatMessageGQL {
  role: String!
  content: String!
  timestamp: String
}

type ChatSessionGQL {
  session_id: String!
  title: String!
  created_at: String
  updated_at: String
  message_count: Int!
}

type SendMessageResult {
  session_id: String!
  reply: String!
  sources: JSON!
}

type SessionHistoryResult {
  session_id: String!
  messages: [ChatMessageGQL!]!
}

type ExtractionResult {
  content_type: String!
  nodes_created: Int!
  relationships_created: Int!
  summary: String!
  source_ref: String!
}

type YouTubeResult {
  video_id: String!
  content_type: String!
  nodes_created: Int!
  relationships_created: Int!
  summary: String!
}

type DeleteResult {
  success: Boolean!
  message: String!
}

input SendMessageInput {
  message: String!
  session_id: String
  use_rag: Boolean = true
}

input ExtractTextInput {
  text: String!
  source_ref: String = ""
  hint: String
}

type Query {
  chatSessions: [ChatSessionGQL!]!
  chatHistory(session_id: String!): SessionHistoryResult
}

type Mutation {
  sendMessage(input: SendMessageInput!): SendMessageResult!
  deleteChatSession(session_id: String!): DeleteResult!
  extractText(input: ExtractTextInput!): ExtractionResult!
  processYoutube(url: String!): YouTubeResult!
}
```

---

## Query & Mutation Examples

All examples below use curl. Replace `localhost:8000` / `localhost:8001` as needed.

### Entity API Examples

#### List all entity types

```bash
curl -X POST http://localhost:8000/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "{ entityTypes { name description properties { name type required } created_at } }"
  }'
```

#### Create an entity type

```bash
curl -X POST http://localhost:8000/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "mutation CreateType($input: CreateEntityTypeInput!) { createEntityType(input: $input) { name description properties { name type required } } }",
    "variables": {
      "input": {
        "name": "Person",
        "description": "A human being",
        "properties": [
          { "name": "firstName", "type": "string", "required": true, "description": "First name" },
          { "name": "age", "type": "int", "required": false, "description": "Age in years" }
        ]
      }
    }
  }'
```

#### Create an entity instance

```bash
curl -X POST http://localhost:8000/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "mutation CreateEntity($input: CreateEntityInput!) { createEntity(input: $input) { id entity_type properties } }",
    "variables": {
      "input": {
        "entity_type": "Person",
        "properties": { "firstName": "Alice", "age": 30 }
      }
    }
  }'
```

#### List entities filtered by type

```bash
curl -X POST http://localhost:8000/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "{ entities(entity_type: \"Person\", limit: 10) { total items { id properties } } }"
  }'
```

#### Update an entity

```bash
curl -X POST http://localhost:8000/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "mutation Update($id: String!, $input: UpdateEntityInput!) { updateEntity(id: $id, input: $input) { id properties } }",
    "variables": {
      "id": "your-entity-uuid",
      "input": { "properties": { "age": 31 } }
    }
  }'
```

#### Delete an entity type (only if no instances exist)

```bash
curl -X POST http://localhost:8000/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "mutation { deleteEntityType(name: \"Person\") { success message } }"
  }'
```

---

### AI Service Examples

#### Send a chat message (creates new session automatically)

```bash
curl -X POST http://localhost:8001/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "mutation Send($input: SendMessageInput!) { sendMessage(input: $input) { session_id reply sources } }",
    "variables": {
      "input": {
        "message": "What is machine learning?",
        "use_rag": true
      }
    }
  }'
```

#### Continue an existing session

```bash
curl -X POST http://localhost:8001/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "mutation Send($input: SendMessageInput!) { sendMessage(input: $input) { session_id reply sources } }",
    "variables": {
      "input": {
        "message": "Can you give me an example?",
        "session_id": "your-session-uuid",
        "use_rag": true
      }
    }
  }'
```

#### List all chat sessions

```bash
curl -X POST http://localhost:8001/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "{ chatSessions { session_id title message_count created_at updated_at } }"
  }'
```

#### Get full session history

```bash
curl -X POST http://localhost:8001/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "query History($sid: String!) { chatHistory(session_id: $sid) { session_id messages { role content timestamp } } }",
    "variables": { "sid": "your-session-uuid" }
  }'
```

#### Extract knowledge from text

```bash
curl -X POST http://localhost:8001/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "mutation Extract($input: ExtractTextInput!) { extractText(input: $input) { content_type nodes_created relationships_created summary source_ref } }",
    "variables": {
      "input": {
        "text": "Python is a high-level programming language created by Guido van Rossum in 1991. It emphasizes code readability and supports multiple programming paradigms including procedural, object-oriented, and functional programming.",
        "source_ref": "manual-entry",
        "hint": "informative"
      }
    }
  }'
```

#### Extract from a YouTube video

```bash
curl -X POST http://localhost:8001/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "mutation YouTube($url: String!) { processYoutube(url: $url) { video_id content_type nodes_created relationships_created summary } }",
    "variables": {
      "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    }
  }'
```

#### Delete a chat session

```bash
curl -X POST http://localhost:8001/graphql \
  -H "Content-Type: application/json" \
  -d '{
    "query": "mutation { deleteChatSession(session_id: \"your-session-uuid\") { success message } }"
  }'
```

---

## Frontend → Backend Contract

The table below maps every frontend action to its GraphQL operation.

| Frontend action                     | Service      | Operation             | Variables                                      |
|------------------------------------|--------------|-----------------------|------------------------------------------------|
| Send chat message                  | AI `:8001`   | `sendMessage`         | `{ message, session_id?, use_rag }`            |
| Load chat sessions sidebar         | AI `:8001`   | `chatSessions`        | —                                              |
| Load session history               | AI `:8001`   | `chatHistory`         | `{ session_id }`                               |
| Delete a chat session              | AI `:8001`   | `deleteChatSession`   | `{ session_id }`                               |
| Extract knowledge from text        | AI `:8001`   | `extractText`         | `{ text, source_ref?, hint? }`                 |
| Process YouTube URL                | AI `:8001`   | `processYoutube`      | `{ url }`                                      |
| List entity schemas                | API `:8000`  | `entityTypes`         | —                                              |
| Create entity schema               | API `:8000`  | `createEntityType`    | `{ input: { name, description, properties } }` |
| List entity records                | API `:8000`  | `entities`            | `{ entity_type?, skip, limit }`                |
| Create entity record               | API `:8000`  | `createEntity`        | `{ input: { entity_type, properties } }`       |

---

## Known Gaps

1. **No KnowledgeNode query in AI Service**: There is currently no GraphQL query to list or search `:KnowledgeNode` nodes. The Knowledge page shows extraction results and chat sessions instead. To add this, expose a `knowledgeNodes(type?: String, limit: Int): [KnowledgeNodeGQL!]!` query in `apps/ai/graphql/queries.py`.

2. **No learning/lesson backend**: The Learn page uses static mock data. There is no entity type or AI service concept for lessons. To make it dynamic, create a `"Lesson"` `:EntityType` via the Entity API and store lesson metadata as `:EntityInstance` nodes.

3. **No streaming**: The AI service `sendMessage` mutation returns the complete reply synchronously. The frontend shows a loading indicator while the mutation is in flight. True streaming would require a GraphQL subscription or SSE endpoint on the backend.

4. **No authentication on backends**: Both GraphQL endpoints are fully open. In production, add JWT validation middleware to FastAPI and pass the NextAuth token as an `Authorization: Bearer <token>` header from Apollo Client.

5. **`lib/api.ts` REST endpoints are stubs**: The original REST-style client in the frontend called non-existent endpoints. All actual API calls now go through Apollo Client using the GraphQL operations in `src/graphql/`.
