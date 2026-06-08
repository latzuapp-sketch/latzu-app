# Latzu Platform

A multi-modal AI platform for knowledge extraction, graph storage, and intelligent chat — built on FastAPI, GraphQL (Strawberry), Neo4j, and Google Gemini.

## Services

| Service | Port | GraphQL Playground |
|---|---|---|
| Entity API | 8000 | http://localhost:8000/graphql |
| AI Service | 8001 | http://localhost:8001/graphql |

## Quick Start

### 1. Prerequisites

- Python 3.12+
- [Poetry](https://python-poetry.org/docs/#installation)
- Neo4j running at `bolt://localhost:7687`
- A Google Gemini API key

### 2. Install dependencies

```bash
cd latzu
poetry install
```

### 3. Configure environment

```bash
cp .env.template .env
# Edit .env — set NEO4J_PASSWORD and GEMINI_API_KEY
```

### 4. Run the services

```bash
# Terminal 1 — Entity API (schemas + CRUD)
poetry run uvicorn apps.api.main:app --reload --port 8000

# Terminal 2 — AI Service (chat, extraction, YouTube)
poetry run uvicorn apps.ai.main:app --reload --port 8001
```

Open http://localhost:8000/graphql and http://localhost:8001/graphql for the interactive GraphQL Playground.

---

## GraphQL API Reference

### Entity API — `http://localhost:8000/graphql`

#### Queries

```graphql
# List all entity type definitions
query {
  entityTypes {
    name
    description
    properties { name type required }
  }
}

# Get a specific entity type
query {
  entityType(name: "Project") {
    name properties { name type }
  }
}

# List entity instances (optionally filter by type)
query {
  entities(entityType: "Project", skip: 0, limit: 20) {
    total
    items { id entityType properties createdAt }
  }
}

# Get a single entity
query {
  entity(id: "uuid-here") {
    id entityType properties
  }
}
```

#### Mutations

```graphql
# Define a new entity type
mutation {
  createEntityType(input: {
    name: "Project"
    description: "A software project"
    properties: [
      { name: "title",  type: "string",  required: true }
      { name: "status", type: "string",  required: false }
      { name: "budget", type: "number",  required: false }
    ]
  }) {
    name properties { name type required }
  }
}

# Create an entity instance
mutation {
  createEntity(input: {
    entityType: "Project"
    properties: { title: "Latzu v2", status: "active", budget: 50000 }
  }) {
    id entityType properties
  }
}

# Update entity properties (merged, not replaced)
mutation {
  updateEntity(id: "uuid-here", input: {
    properties: { status: "completed" }
  }) {
    id properties
  }
}

# Delete entity type / instance
mutation { deleteEntityType(name: "Project") { success message } }
mutation { deleteEntity(id: "uuid-here") { success message } }
```

---

### AI Service — `http://localhost:8001/graphql`

#### Queries

```graphql
# List chat sessions
query {
  chatSessions {
    sessionId title messageCount updatedAt
  }
}

# Get session history
query {
  chatHistory(sessionId: "uuid-here") {
    sessionId
    messages { role content timestamp }
  }
}
```

#### Mutations

```graphql
# Start or continue a conversation (omit sessionId to create a new one)
mutation {
  sendMessage(input: {
    message: "What are the main concepts in the knowledge graph?"
    sessionId: null
    useRag: true
  }) {
    sessionId
    reply
    sources
  }
}

# Extract knowledge graph from text
mutation {
  extractText(input: {
    text: "In 1969 Neil Armstrong became the first human to walk on the Moon..."
    sourceRef: "apollo-11-article"
    hint: null   # or "narrative" | "informative" | "universal"
  }) {
    contentType
    nodesCreated
    relationshipsCreated
    summary
  }
}

# Process a YouTube video
mutation {
  processYoutube(url: "https://www.youtube.com/watch?v=dQw4w9WgXcQ") {
    videoId
    contentType
    nodesCreated
    relationshipsCreated
    summary
  }
}

# Delete a chat session
mutation {
  deleteChatSession(sessionId: "uuid-here") { success message }
}
```

---

## Project Structure

```
latzu/
├── apps/
│   ├── api/                    # Entity API — port 8000
│   │   ├── main.py             # FastAPI app + GraphQL mount
│   │   └── graphql/
│   │       ├── types.py        # Strawberry output + input types
│   │       ├── queries.py      # Query resolvers
│   │       └── mutations.py    # Mutation resolvers
│   └── ai/                     # AI Service — port 8001
│       ├── main.py             # FastAPI app + GraphQL mount
│       ├── graphql/
│       │   ├── types.py
│       │   ├── queries.py
│       │   └── mutations.py
│       ├── services/
│       │   ├── gemini.py       # Gemini API client
│       │   ├── embeddings.py   # Vector embeddings + search
│       │   ├── chat.py         # Session management + RAG
│       │   ├── extraction.py   # Text → Knowledge Graph
│       │   └── youtube.py      # YouTube transcript pipeline
│       └── models/
│           ├── chat.py
│           └── extraction.py
├── core/
│   ├── db.py                   # Neo4j async driver + helpers
│   ├── config.py               # Pydantic Settings
│   └── logging.py              # Logging setup
├── pyproject.toml
├── .env.template
└── README.md
```

## Developer Notes

- **Add dependency:** `poetry add <package>`
- **Lint:** `poetry run ruff check .`
- **Type check:** `poetry run mypy .`
- **Change AI model:** Set `AI_MODEL_NAME` in `.env`
- **Vertex AI:** Set `VERTEX_AI_PROJECT` and `VERTEX_AI_LOCATION` instead of `GEMINI_API_KEY`
# latzu-app
# latzu-app
# latzu
# latzu
# latzu
# latzu
# latzu
# latzu
