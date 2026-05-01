# Technical Challenges: Book Intelligence Pipeline & Knowledge Graph Migration

A deep-dive into the engineering problems solved when building an AI-powered book guide system on top of a real-time knowledge graph, with a Neo4j backend and Next.js 14 frontend.

---

## 1. Context and Goal

The product is **Latzu** — an adaptive intelligence platform built on a Neo4j knowledge graph, FastAPI + Strawberry GraphQL backend, and Next.js 14 App Router frontend. The Biblioteca section needed to evolve from a static list of 13 books to a living, AI-enriched library of 78+ books deeply integrated with the user's personal knowledge graph.

Two major problems needed solving in sequence:

1. **Content generation at scale** — how to produce structured, high-quality educational content for dozens of books without paying per-book human curation costs
2. **Data migration** — how to move the frontend off a hardcoded TypeScript file and onto a live, queryable graph that can support personalization and cross-book relationships

---

## 2. Challenge 1 — AI Content Pipeline with Intelligent Tagging

### The Problem

Adding deep content (summaries, chapter breakdowns, critical analysis, exercises) to 78 books by hand is weeks of work. The content also needed to serve a dual purpose: rich UI display AND semantic nodes for the Neo4j knowledge graph that powers personalized recommendations.

### Design Decisions

**Direct SDK vs. HTTP calls to a running server**

The obvious approach was to POST to the backend's `/graphql` endpoint. The chosen approach was to import `apps.ai.services.llm.generate_json` directly — the script lives in the same Poetry environment. This eliminates the network hop, removes the dependency on a running server, and allows the pipeline to run as a standalone CLI tool without any infrastructure overhead.

```python
# Same virtualenv — just import
from apps.ai.services.llm import generate_json
```

**Structured output with validation and retry**

Gemini returns free-form text, so structured extraction is fragile. The pipeline uses a prompt that explicitly specifies a JSON schema with 8 required fields, then validates the response fields and retries up to 3 times with exponential backoff on failure or malformed output:

```python
async def enrich_book(book: dict, dry_run: bool = False) -> dict:
    for attempt in range(1, 4):
        try:
            data = await generate_json(prompt, model=settings.content_model_name)
            _validate(data)   # checks required keys and minimum content length
            return data
        except Exception as exc:
            wait = 2 ** attempt * 4   # 8s, 16s, 32s
            await asyncio.sleep(wait)
    raise last_exc
```

**Checkpoint/resume for long-running jobs**

Processing 78 books with a remote API, rate limits, and possible interruptions requires resilience. Every result is persisted immediately to `output/checkpoint.json` keyed by book ID with status `"done"` or `"error"`. On restart, the pipeline skips any `"done"` book — no wasted API calls, no duplicate content, safe to kill and resume.

```python
# On each completion:
checkpoint[bid] = {"status": "done", "data": data, "ts": now}
save_checkpoint(checkpoint)  # atomic write

# On startup, build queue:
queue = [b for b in catalog if checkpoint.get(b["id"], {}).get("status") != "done"]
```

**Concurrency with `asyncio.Semaphore`**

78 sequential Gemini calls at ~15s each = 20 minutes. Running all 78 in parallel hits rate limits immediately. The pipeline uses a semaphore to bound concurrency to 4 simultaneous calls — measured empirically to stay under the 503 rate-limit threshold:

```python
sem = asyncio.Semaphore(args.concurrency)   # default: 4

async def process_one(book):
    async with sem:
        await enrich_book(book)

await asyncio.gather(*[process_one(b) for b in queue])
```

Wall-clock time dropped from ~20 min sequential to ~5 min with concurrency=4.

### The Tag Normalization Problem

Gemini generates tags in both Spanish and English, singular and plural, with accents and without. If left as-is, the knowledge graph would have `"habits"`, `"habitos"`, `"hábitos"`, and `"habito"` as four different nodes representing the same concept — making graph traversal nearly useless.

The solution is a canonical tag dictionary with 70+ aliases mapping to normalized Spanish IDs:

```python
TAG_ALIASES: dict[str, str] = {
    "habits": "habitos",
    "hábitos": "habitos",
    "habito": "habitos",
    "mindset": "mentalidad",
    "leadership": "liderazgo",
    "decision-making": "toma-de-decisiones",
    "decision making": "toma-de-decisiones",
    "time management": "gestion-del-tiempo",
    # ... 65 more entries
}

def normalize_tags(raw: list[str]) -> list[str]:
    seen, result = set(), []
    for tag in raw:
        canonical = TAG_ALIASES.get(tag.lower(), tag.lower())
        canonical = re.sub(r"[^a-z0-9áéíóúüñ\-]", "-", canonical).strip("-")
        if canonical and canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
    return result
```

This ensures that when the knowledge graph later asks "what books share the `productividad` concept with a user's notes?", the traversal finds everything regardless of what language the AI originally used.

### TypeScript Code Generation with Template Literal Escaping

The pipeline generates valid TypeScript as a side-effect of processing — so the output can be immediately dropped into the Next.js codebase without any manual conversion. The non-obvious problem: book content contains backtick characters and `${...}` patterns, both of which break TypeScript template literals.

```python
def _ts_string(s: str) -> str:
    """Render a Python string as a TypeScript template literal."""
    escaped = (
        s.replace("\\", "\\\\")   # backslash first to avoid double-escaping
         .replace("`", "\\`")      # backtick inside template literal
         .replace("${", "\\${")    # template expression syntax
    )
    return f"`{escaped}`"
```

A second subtle bug: the footer template was a regular string (`"""`), not an f-string, so `{{ }}` double-braces intended for `str.format()` escaping appeared literally in the output. The fix was to use single braces directly in the footer since it never goes through `.format()`.

---

## 3. Challenge 2 — Knowledge Graph Design for Books

### The Dual-Purpose Node Problem

A book node serves two different consumers with conflicting requirements:

- The **library UI** needs rich, structured data: full markdown overview, chapter array, exercises, author, cover gradient
- The **recommendation engine** needs lightweight traversal nodes with tags and relationships

Storing everything in one `KnowledgeNode` risks property bloat; splitting into two node types means joining on every library query. The chosen approach: **one node, all data**, with the graph relationships carrying the semantic weight. Each book node stores the full payload as properties (serialized JSON for arrays), and the graph layer stores the relational structure separately:

```
(book::atomic-habits) -[:CONTAINS]-> (concept::identity_based_habits)
(book::atomic-habits) -[:PART_OF]->  (domain::habitos)
(concept::four_laws)  -[:RELATED_TO]-> (concept::compounding_effect)  # shared tag
```

The `RELATED_TO` edges between concepts from different books are the most valuable: they enable queries like "the user is interested in `habitos` — what concepts from other books are related to concepts they already know?"

### Cross-Book Relationship Generation

Cross-book `RELATED_TO` edges are derived automatically from shared tags between concepts:

```python
tag_to_concepts: dict[str, list[str]] = {}

# While building concept nodes:
for tag in concept.get("related_tags", []):
    tag_to_concepts.setdefault(tag, []).append(concept_node_id)

# After all books are processed:
for tag, concept_ids in tag_to_concepts.items():
    for i in range(len(concept_ids)):
        for j in range(i + 1, len(concept_ids)):
            a, b = concept_ids[i], concept_ids[j]
            # Only connect concepts from different books
            if a.split("::")[1].split("_")[0] != b.split("::")[1].split("_")[0]:
                relationships.append({"from": a, "to": b, "type": "RELATED_TO", "weight": 0.7})
```

With 78 books × ~5 concepts × ~2 tags per concept, this generates 6,648 cross-book edges automatically — a knowledge graph that would take months to hand-curate.

---

## 4. Challenge 3 — Neo4j Import Performance

### The N+1 Problem at 7,119 Queries

The initial push implementation issued one Cypher `MERGE` per node and one per relationship. With a remote Neo4j Aura instance (hosted, non-local), each round-trip takes ~10-50ms. Estimated total: **70 minutes** for 7,119 relationships.

```python
# Naive: one query per relationship
for rel in relationships:
    await run_write("MATCH (a {id: $from}), (b {id: $to}) MERGE (a)-[r:...]->(b)", ...)
    # 7119 network round-trips to Aura
```

The CartesianProduct warning from Neo4j on `MATCH (a {...}), (b {...})` also signals that two independent scans were happening instead of indexed lookups.

### Solution: UNWIND Batching + Typed Grouping

The fix uses two patterns:

**1. UNWIND to batch nodes** — send 100 nodes per query instead of 1:

```python
BATCH = 100

for i in range(0, len(nodes), BATCH):
    batch = nodes[i : i + BATCH]
    await run_write("""
        UNWIND $batch AS row
        MERGE (n:KnowledgeNode {id: row.id})
        ON CREATE SET n = row, n.created_at = $now
        ON MATCH  SET n += row, n.updated_at = $now
    """, {"batch": batch, "now": now})
```

**2. Group relationships by type** — Cypher relationship types can't be parameterized, so grouping by type lets each batch run the same query template. Within each type, UNWIND again:

```python
from itertools import groupby

for rel_type, group in groupby(sorted(relationships, key=lambda r: r["type"]), ...):
    rels = list(group)
    for i in range(0, len(rels), BATCH):
        batch = rels[i : i + BATCH]
        await run_write(f"""
            UNWIND $batch AS row
            MATCH (a:KnowledgeNode {{id: row.from_id}})
            WITH a, row
            MATCH (b:KnowledgeNode {{id: row.to_id}})
            MERGE (a)-[r:{rel_type}]->(b)
            ON CREATE SET r.weight = row.weight, r.created_at = $now
            ON MATCH  SET r.weight = row.weight
        """, {"batch": [...], "now": now})
```

The `WITH a, row` between the two `MATCH` clauses eliminates the CartesianProduct — Neo4j executes the second MATCH in the context of the first, using the unique constraint on `id` for a direct index lookup.

**Result: 477 nodes + 7,119 relationships pushed in 50 seconds instead of 70 minutes** — a 84× speedup.

A unique constraint was also added to enforce MERGE correctness:

```python
# core/db.py
"CREATE CONSTRAINT knowledge_node_id IF NOT EXISTS "
"FOR (n:KnowledgeNode) REQUIRE n.id IS UNIQUE"
```

---

## 5. Challenge 4 — Migrating the Frontend off Static Data

### The Problem

The library page imported `CURATED_BOOKS` from a hardcoded TypeScript file. This is fast and zero-dependency for 13 books but doesn't scale: 78 books makes the file ~910KB, it can't be filtered server-side, and it has no connection to the user's knowledge graph.

### End-to-End Architecture

The migration involves 5 layers:

```
Neo4j (book KnowledgeNodes)
  → FastAPI + Strawberry GraphQL (libraryBooks query)
    → Apollo Client (GET_LIBRARY_BOOKS operation)
      → useLibraryBooks hook (type mapping)
        → ReadingsTab (React component)
```

**Backend — Strawberry type + Cypher resolver**

The GraphQL type mirrors the TypeScript `LibraryBook` interface exactly, with the Python-side deserializing the JSON strings stored in Neo4j back into proper typed lists:

```python
@strawberry.type
class LibraryBookGQL:
    id: str
    book_id: str
    title: str
    chapters: list[LibraryBookChapterGQL]
    exercises: list[LibraryBookExerciseGQL]
    tags: list[str]
    # ... all other fields

async def library_books(self, category: Optional[str] = None, ...) -> list[LibraryBookGQL]:
    rows = await run_query("""
        MATCH (n:KnowledgeNode)
        WHERE n.type = 'book' AND n.source_ref STARTS WITH 'curated:'
          AND ($category IS NULL OR n.category = $category)
        RETURN n ORDER BY n.name ASC LIMIT $limit
    """, ...)

    def _parse(val) -> list:
        if isinstance(val, list): return val      # already deserialized
        try: return json.loads(val)               # stored as JSON string
        except: return []

    return [LibraryBookGQL(
        chapters=[LibraryBookChapterGQL(**c) for c in _parse(n.get("chapters"))],
        exercises=[LibraryBookExerciseGQL(**e) for e in _parse(n.get("exercises"))],
        tags=_parse(n.get("tags")),
        ...
    ) for r in rows for n in [r["n"]]]
```

**Frontend — hook with type mapping**

Strawberry auto-converts Python `snake_case` to GraphQL `camelCase` (`cover_gradient` → `coverGradient`). The hook maps from the API type to the internal `LibraryBook` type that the existing components already use:

```typescript
function toLibraryBook(b: LibraryBookAPI): LibraryBook {
  return {
    id: b.bookId,           // "book::atomic-habits" → "atomic-habits"
    coverGradient: b.coverGradient,
    chapters: b.chapters,   // already typed correctly
    // ...
  };
}

export function useLibraryBooks(filters = {}) {
  const { data, loading, error } = useQuery<{ libraryBooks: LibraryBookAPI[] }>(
    GET_LIBRARY_BOOKS,
    { client: aiClient, variables: { limit: 200 } }
  );
  return {
    books: (data?.libraryBooks ?? []).map(toLibraryBook),
    loading,
    error: error?.message ?? null,
  };
}
```

**Zero breaking changes** — the existing `BookCard` and `BookDetail` components received no modifications. They still consume `LibraryBook` objects. The only change to `library/page.tsx` was replacing the static import with the hook call and adding loading/error states.

---

## 6. Key Technical Decisions Summary

| Decision | Alternative Considered | Reason Chosen |
|---|---|---|
| Direct Python import for pipeline | HTTP calls to running backend | Zero infra dependency, faster, same virtualenv |
| Checkpoint JSON for resume | Re-run everything on failure | API calls cost money and time; idempotency is free |
| Store full book data on KnowledgeNode | Separate `Book` label | Avoids joins on read, one MATCH returns everything |
| JSON strings for array properties | Neo4j native lists | Consistent serialization, survives MERGE `+=` correctly |
| UNWIND batching for Neo4j import | Individual MERGE per node/rel | 84× faster on remote Aura (50s vs 70min) |
| `WITH a, row` between MATCH clauses | Comma-separated MATCH | Eliminates CartesianProduct, uses id index correctly |
| Static TypeScript file as fallback | Remove it entirely | Kept as snapshot; still useful for SSR/tests without DB |

---

## 7. Numbers

| Metric | Value |
|---|---|
| Books enriched | 78 |
| Gemini API calls | 78 (each generating ~6 chapters, 3 exercises, 5 concepts) |
| Pipeline wall-clock time | ~5 min (concurrency=4) |
| Neo4j nodes pushed | 477 (78 books + 393 concepts + 6 domains) |
| Neo4j relationships pushed | 7,119 (393 CONTAINS + 78 PART_OF + 6,648 RELATED_TO) |
| Import time (batched) | 50 seconds |
| Import time (naive) | ~70 minutes |
| Tag aliases normalized | 70+ |
| TypeScript type errors after migration | 0 |
| Frontend components modified | 2 (page + hook) |
| Backend components modified | 3 (types + queries + db constraints) |
