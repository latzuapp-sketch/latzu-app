# Smart Organizer Agent — Design

**Date:** 2026-04-30  
**Status:** Approved, implementation starting  
**Files affected:** `apps/ai/services/organizer.py`, `apps/ai/services/interactions.py`, `core/db.py`, `apps/ai/graphql/`

---

## Goal

Transform the organizer agent from a reactive event-counter into a deeply intelligent system that:

1. Maintains a **persistent, evolving mental model** of the user (not rebuilt each cycle)
2. Acts as a **second brain curator** — reads actual content, merges duplicates, builds concept hierarchies, connects ideas across domains
3. Functions as a **proactive life advisor** — knows what the user is trying to achieve, what's blocking them, and sends the right message at the right moment with autonomy over timing

---

## Architecture — Three Layers

```
Layer 3 — PROACTIVE ADVISOR
  "What should this user work on? What are they neglecting?
   What pattern is hurting them? Send the right message, at the right time."
          │
          ▼
Layer 2 — SECOND BRAIN CURATOR
  "Read everything. Merge duplicates. Build concept hierarchies.
   Connect ideas across domains. Distill scattered notes into clean knowledge."
          │
          ▼
Layer 1 — PERSISTENT USER MODEL
  "Not rebuilt each cycle — updated incrementally.
   Tracks: life areas, current focus, momentum, blockers,
   long-term goals, behavior patterns, knowledge frontier."
```

Each reflection cycle outputs three things:
- A **model delta** — updated understanding of the user
- **Graph intents** — structural changes to the knowledge graph
- **Focus signals** — notifications with agent-chosen delivery time

---

## Reflection Depths

Three depths, triggered differently:

| Depth | Trigger | What it reads | Purpose |
|---|---|---|---|
| **Lightweight** | 8 events + 4h cooldown | New events + hot nodes + UserModel | Quick housekeeping, small intents |
| **Medium** | Significant event: `plan.created`, `task.completed`, `book.completed` | Above + recent notes text + active tasks + last 50 chat messages | Link new activity to existing knowledge, adjust tasks |
| **Deep** | Once daily + manual `triggerReflection` | Everything: full notes, last 200 chat messages, study outcomes, workspace structure, node relationships, dismissed FocusSignals | Full curation pass, life area detection, synthesis nodes, behavioral pattern update |

### Content the Agent Now Reads

| Currently reads | Will also read |
|---|---|
| `InteractionEvent` (what happened) | Note text, chat messages (what was said/written) |
| `heat_score` (what's hot) | Task descriptions + due dates + status |
| `UserMemory.summary` | Study outcomes + knowledge gaps |
| 15 hot nodes | Node relationships + graph topology around hot clusters |
| — | Dismissed FocusSignals (what user ignored = signal too) |

---

## New Node Types

### `UserModel` — persistent mental model of the user

```cypher
(:UserModel {
  user_id,
  life_areas,          -- JSON: [{name, description, node_ids, strength, last_active}]
  current_focus,       -- "Studying ML fundamentals for university exam"
  long_term_goals,     -- JSON: ["Get ML engineering job", "Finish thesis by July"]
  momentum_topics,     -- JSON: ["neural networks", "calculus", "Python"]
  stale_areas,         -- JSON: ["personal finance", "English writing"]
  blockers,            -- JSON: ["hasn't reviewed study plan in 8 days", "3 overdue tasks"]
  behavior_patterns,   -- JSON: ["studies in short bursts", "saves notes but rarely reviews them"]
  knowledge_frontier,  -- JSON: topics at the edge of what user knows
  model_version,       -- int, incremented each cycle
  last_deep_reflection,
  updated_at
})
```

One node per user. Updated each cycle, never rebuilt. Seeds from `UserMemory` on first run.

### `FocusSignal` — notification with agent-chosen delivery time

```cypher
(:FocusSignal {
  id, user_id,
  message,             -- "You haven't touched your thesis plan in 6 days. Your exam is in 12."
  type,                -- insight | reminder | action | nudge | celebration | redirect
  deliver_at,          -- agent decides: ISO8601 timestamp
  context,             -- why it was generated (internal, not shown to user)
  related_node_ids,    -- JSON array
  action_payload,      -- optional: action the user can take directly from the notification
  status               -- pending | sent | dismissed | acted
  created_at
})
```

The future notification service is a simple poller: deliver anything where `deliver_at <= now AND status = 'pending'`.

### `LifeArea` — auto-detected cluster of the user's life

```cypher
(:LifeArea {
  id, user_id,
  name,                -- "Machine Learning", "Thesis", "Personal Finance"
  description,
  confidence,          -- 0.0–1.0
  last_active,
  created_at, updated_at
})
(:LifeArea)-[:CONTAINS]->(:KnowledgeNode)
```

Auto-detected by the agent. Never created by the user. Confidence grows as more evidence accumulates.

---

## New Intent Types

| Intent | What it does | Risk |
|---|---|---|
| `merge_nodes` | Combines two near-duplicate `KnowledgeNode`s, redirects all edges | medium |
| `create_synthesis_node` | Distills scattered notes/chats on a topic into one clean `KnowledgeNode` | low |
| `extract_concept` | Pulls a concept from a chat or note, creates a new `KnowledgeNode` | low |
| `create_life_area` | Declares a new `LifeArea`, links relevant nodes | low |
| `link_to_life_area` | Connects an existing node to a `LifeArea` | low |
| `build_hierarchy` | Creates `PART_OF` / `CONTAINS` edges to organize nodes into a concept tree | low |
| `update_task_priority` | Sets priority on a planning task based on engagement + deadlines | medium |
| `update_task_due` | Suggests a new due date when the current one is unrealistic | medium |
| `deprecate_node` | Marks a node as outdated/superseded | medium |
| `queue_focus_signal` | Writes a `FocusSignal` with agent-chosen `deliver_at` | low |

---

## Two-Phase LLM Design

### Call 1 — World Model Update

```
System: "You are maintaining a persistent, evolving mental model of a user.
You have their history. Update the model based on new observations.
Be analytical and honest — especially about patterns that hurt their progress."

Input:  current UserModel + new observations + deep context
Output: {
  model_delta: {
    life_areas, current_focus, momentum_topics,
    stale_areas, blockers, behavior_patterns,
    knowledge_frontier, long_term_goals
  },
  graph_health: "fragmented" | "healthy" | "stale" | "growing",
  key_observations: ["User saves notes on ML but never reviews them",
                     "Thesis tasks untouched for 8 days despite exam in 12"]
}
```

### Call 2 — Actions + Signals

```
System: "Given everything you know about this user, take concrete actions.
Restructure their graph. Tell them what matters. Choose the right moment."

Input:  updated UserModel + key_observations + available graph operations
Output: {
  intents: [AgentIntent],
  focus_signals: [{
    message: "...",
    type: "nudge",
    deliver_at: "2026-05-01T08:00:00",
    context: "8 days since thesis plan touched, exam in 12 days"
  }]
}
```

Two calls instead of one because: the first builds understanding without the pressure of producing actions. The second acts from a clear mental model. One combined call produces shallow actions.

---

## Implementation Plan — 4 Layers

### Layer 1 — Persistent UserModel *(foundation)*
- [ ] Add `UserModel` node + Neo4j constraint in `core/db.py`
- [ ] Add `get_or_create_user_model()` and `update_user_model()` to `organizer.py`
- [ ] Replace `build_user_context()` with incremental update that reads current `UserModel`
- [ ] Seed `UserModel` from existing `UserMemory` on first run
- [ ] Add `userModel` GraphQL query

### Layer 2 — Deep Context Reader *(makes LLM smart)*
- [ ] Add `read_notes_content()` — reads Flashcard nodes with actual text
- [ ] Add `read_chat_messages()` — reads recent ChatMessage nodes
- [ ] Add `read_active_tasks()` — reads EntityInstance tasks with content + due dates
- [ ] Add `read_study_outcomes()` — reads recent quiz scores, knowledge gaps
- [ ] Wire three reflection depths with appropriate readers per depth
- [ ] Add significant-event triggers in `record_interaction()`

### Layer 3 — Richer Graph Operations *(the curation brain)*
- [ ] Add `LifeArea` node + Neo4j constraint
- [ ] Implement new intent executors: `merge_nodes`, `create_synthesis_node`, `create_life_area`, `link_to_life_area`, `update_task_priority`, `update_task_due`, `extract_concept`, `build_hierarchy`
- [ ] Replace single LLM call with two-phase design
- [ ] Add `update_user_model()` write-back after Phase 1

### Layer 4 — Focus Signals *(the advisor output)*
- [ ] Add `FocusSignal` node + Neo4j constraint
- [ ] Add `queue_focus_signals()` — persists signals from Phase 2 output
- [ ] Add `focusSignals` GraphQL query + `dismissFocusSignal` mutation
- [ ] Mount `IntentPanel` + signal display in dashboard layout

---

## GraphQL Additions

```graphql
# New queries
userModel(userId: String!): UserModel
focusSignals(userId: String!, status: String, limit: Int): [FocusSignal!]!
lifeAreas(userId: String!): [LifeArea!]!

# New mutations
dismissFocusSignal(signalId: String!): Boolean!
triggerDeepReflection(): Boolean!   # forces a deep cycle now
```

---

## Key Design Constraints

1. **Reflection never blocks the request path** — always `asyncio.create_task()`
2. **LLM calls only during reflection** — not during `record_interaction()`
3. **`deliver_at` is always agent-chosen** — notification service never decides timing
4. **`UserModel` is never fully rebuilt** — always a delta merge, preserves history
5. **Dismissed FocusSignals are retained** — dismissal pattern informs future signals
