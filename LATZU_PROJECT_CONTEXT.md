# LATZU — Project Context & Status

> This file is the single source of truth for understanding the Latzu codebase.
> Update it whenever a feature changes state. Read it at the start of every session.
> Last updated: 2026-05-01

---

## 0. Active Refactor — Simplification (branch: `refactor/simplification`)

A simplification refactor is **in progress**. Plan: `docs/plans/2026-05-01-simplification.md`.

**Done so far** (already committed on branch):
- Deleted dead per-service entry points (`apps/api/main.py`, `apps/ai/main.py`).
- Deleted WhatsApp router/service (`apps/api/routers/whatsapp.py`, `apps/api/services/whatsapp.py`) and `whatsapp_*` env settings — never reachable from `apps/main.py` (the live entry).
- Deleted BKT subsystem (`apps/ai/services/learning/` directory, `apps/ai/routers/learning.py`, `scripts/seed_learning.py`) and unwired from `apps/main.py` lifespan.
- Deleted multi-agent sub-process layer: `books_agent.py`, `planning_agent.py`, `agent_bus.py`. Master `organizer.py` now reads context directly without sub-agent overlay.
- Deleted `agentNetworkStatus` query, `triggerAgentNetwork` mutation, `AgentSummaryGQL`, `AgentNetworkStatusGQL`, frontend `useAgentNetwork.ts`, and unused `RecommendationPanel.tsx`.
- Deleted redundant `/knowledge` redirect page.
- Untracked 1,584 `__pycache__/*.pyc` files and added proper `.gitignore` rules.
- Added missing EntityType seeds (`Project`, `Board`, `BoardList`, `TaskComment`, `ActivityEvent`) so the planning page works.

**Still pending** (each is a multi-hour focused refactor — see plan):
- M1: merge `UserMemory` + `UserModel` → single `UserContext` mental-model node.
- M2: merge `chat.py` + `study_agent.py` + `workspace_organizer.py` → one `AgentRunner` runtime.
- M3: merge `AgentIntent` + `FocusSignal` → `AgentAction { visibility, requiresResponse }`.
- M5: replace 6-step goal clarification state machine with flexible asking (goal as KnowledgeNode).
- M6: collapse 3 reflection depths into one `reflect(budget)`. *(Code is already conditional on `depth` — full collapse adds little; deferred unless a real simplification emerges.)*
- M7: merge 6 notification surfaces into one unified inbox.
- Frontend: merge `useLibrary` + `useKnowledge` → `useGraph`; `usePlans` + `useGoals` + `usePlanning` + `usePlanHealth` → `usePlans`; `useOrganizerAgent` + `useGoals` → `useAgent`. Fold `/personalizando` into onboarding.
- `recordInteraction` (legacy) → `trackInteraction` migration in DailyDigest.

When picking up the refactor: read the plan file first, then resume from the next pending tier in dependency order.

---

## 1. What Is Latzu

Latzu is an **adaptive intelligence platform** for students and lifelong learners. It combines:

- A **personal knowledge graph** (Neo4j) that grows with every interaction
- **Conversational AI** with RAG over the user's own graph
- **Spaced repetition** (SM-2) for long-term retention
- **Study planning** with an agentic assistant that adapts based on outcomes
- A **self-organizing workspace** agent that proactively proposes improvements
- A **curated book library** (78 books) enriched with AI-generated content

**Target user**: University students and self-learners in Latin America (Colombia as initial wedge).

**Business model**: Freemium with Stripe integration (free tier / Pro plan).

---

## 2. Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.12, FastAPI 0.115, Strawberry GraphQL 0.312 |
| Database | Neo4j Aura (hosted cloud, graph DB) |
| AI | Google Gemini 2.0 Flash (default) or Azure OpenAI (switchable via `AI_PROVIDER`) |
| Embeddings | `text-embedding-004` (768 dimensions, cosine similarity) |
| Frontend | Next.js 16, React 19, TypeScript, Tailwind CSS 4, Shadcn/UI |
| GraphQL client | Apollo Client 3.13 |
| Auth | NextAuth.js (credentials + Google OAuth), JWT HS256 |
| Real-time | Socket.IO (backend) + Socket.IO Client (frontend) |
| Deployment | Google Cloud Run (via `scripts/deploy.sh`) |
| Observability | LangSmith (optional, set `LANGCHAIN_TRACING_V2=true`) |

---

## 3. Repository Structure

```
latzu/
├── apps/
│   ├── main.py                  ← Unified FastAPI app (Entity API + AI Service merged)
│   ├── api/                     ← Entity schema system
│   │   ├── graphql/queries.py
│   │   ├── graphql/mutations.py
│   │   ├── graphql/types.py
│   │   └── routers/auth.py
│   └── ai/                      ← All AI capabilities
│       ├── graphql/queries.py
│       ├── graphql/mutations.py
│       ├── graphql/types.py
│       └── services/
│           ├── chat.py
│           ├── memory.py
│           ├── personalization.py
│           ├── briefing.py
│           ├── srs.py
│           ├── study_agent.py
│           ├── study_content.py
│           ├── study_outcomes.py
│           ├── study_notifications.py
│           ├── organizer.py        ← Reflective organizer agent
│           ├── interactions.py     ← Interaction tracking + heat scores
│           ├── extraction.py       ← Text → knowledge graph
│           ├── embeddings.py       ← Vector storage + semantic search
│           ├── youtube.py
│           ├── llm.py              ← Provider abstraction (Gemini / Azure)
│           ├── gemini.py
│           ├── azure_openai.py
│           ├── agent_tools.py      ← ToolExecutor for function calling
│           ├── tracing.py
│           └── learning/           ← BKT (Bayesian Knowledge Tracing)
├── core/
│   ├── config.py                ← Pydantic Settings (all env vars)
│   ├── db.py                    ← Neo4j async driver + ensure_constraints()
│   ├── auth.py                  ← require_user() JWT validator
│   └── graphql_types.py         ← Shared GQL types (DeleteResult, etc.)
├── latzu-platform/              ← Next.js frontend
│   └── src/
│       ├── app/
│       │   ├── (auth)/          ← login, register, onboarding, personalizando
│       │   └── (dashboard)/     ← all main pages (chat, study, planning, etc.)
│       ├── components/          ← React components
│       ├── hooks/               ← Custom hooks (data fetching + mutations)
│       ├── graphql/             ← GQL operations + TypeScript types
│       └── lib/                 ← Apollo, auth config, SM-2 algo, utils
├── scripts/
│   ├── enrich_books.py          ← Book enrichment pipeline (Gemini + checkpoint)
│   ├── book_catalog.json        ← 78-book input catalog
│   ├── deploy.sh                ← Cloud Run deploy
│   └── seed.py / seed_learning.py
├── core/db.py
├── .env.template
├── pyproject.toml
├── Dockerfile
├── CLAUDE.md
├── BACKEND.md
└── docs/
    └── TECHNICAL_CHALLENGES_SESSION.md
```

---

## 4. Architecture: How It All Connects

```
Browser (Next.js)
     │
     ├── Apollo Client ──────────► GraphQL /graphql
     │                              (unified: Entity + AI queries/mutations)
     └── Socket.IO ──────────────► /ws  (real-time)
                                        │
                                   FastAPI (main.py)
                                        │
                         ┌──────────────┼──────────────┐
                         │              │              │
                    Entity API      AI Service     Auth Routers
                    (CRUD)         (Chat/RAG/      (/api/auth/*)
                                    Extract/SRS)
                                        │
                              ┌─────────┼──────────┐
                              │         │          │
                           Neo4j    Gemini API   Embeddings
                         (graph)    (LLM calls)  (768-dim vectors)
```

### Key Architectural Decision: Unified Service
Originally two separate services (port 8000 entity, port 8001 AI). **Now merged into one** in `apps/main.py`. Both share Neo4j, JWT auth, and config. The merged GraphQL schema is assembled by combining the two Query/Mutation classes with `strawberry.merge_types`.

---

## 5. Feature Map & Status

### 5.1 Authentication & Users

| Feature | Status | Notes |
|---|---|---|
| Email + password login | ✅ Working | bcrypt 12 rounds, JWT HS256 |
| Google OAuth | ✅ Working | NextAuth + `/api/auth/sync` callback |
| Register / onboarding flow | ✅ Working | 4-page wizard: profile type → interests → goals → personalization |
| Tenant isolation | ✅ Working | email domain → tenant_id |
| JWT validation middleware | ✅ Working | `require_user()` on all protected mutations |
| Password reset | ❌ Missing | No forgot-password flow |
| Email verification | ❌ Missing | Users sign up without verifying email |
| Session refresh / token rotation | ⚠️ Partial | Frontend refreshes on page load but no auto-refresh |

---

### 5.2 Entity Schema System (Dynamic Types)

Allows defining arbitrary entity types at runtime (like Airtable/Notion databases).

| Feature | Status | Notes |
|---|---|---|
| Create / update / delete EntityType | ✅ Working | Validates type doesn't exist before create |
| Create / update / delete EntityInstance | ✅ Working | Properties stored as JSON |
| EntityRelationships (CRUD) | ✅ Working | MERGE-based, idempotent |
| Paginated entity listing | ✅ Working | skip + limit |
| Properties validation | ⚠️ Partial | Type definition exists but validation is not enforced at write time |
| Seeded types: ActionPlan, PlanningTask | ✅ Working | Created at app startup |

---

### 5.3 Knowledge Graph / Biblioteca (Library)

The core knowledge storage layer — both user-generated nodes and curated book data.

| Feature | Status | Notes |
|---|---|---|
| Extract text → knowledge nodes | ✅ Working | 3 strategies: narrative, informative, universal |
| Extract from URL (scrapeUrl) | ✅ Working | httpx fetch → strip HTML → extract |
| Extract from YouTube | ✅ Working | youtube-transcript-api → extract |
| Vector embeddings (768-dim cosine) | ✅ Working | Gemini text-embedding-004 |
| Semantic search (`vector_search`) | ✅ Working | Neo4j vector index, minScore 0.65 |
| Full-text search on nodes | ✅ Working | toLower CONTAINS in Cypher |
| User-scoped visibility (private/public) | ✅ Working | user_id filter + visibility flag |
| KnowledgeNode CRUD (update/delete) | ✅ Working |  |
| AI rewrite node content | ✅ Working | Gemini rewrites: improve, summarize, expand, simplify, fix, translate_en — returns preview only |
| Cross-book RELATED_TO relationships | ✅ Working | 6,648 edges generated from shared tags |
| Heat scores on nodes | ✅ Working | Exponential decay λ=0.099 (~7h half-life) |
| `source_ref` provenance tracking | ✅ Working | "curated:", "youtube:", free text |
| Node properties serialization | ✅ Working | JSON strings (survives MERGE `+=` correctly) |

**Curated Library (78 books)**

| Feature | Status | Notes |
|---|---|---|
| AI-enriched metadata (Gemini pipeline) | ✅ Working | 78 books × chapters/exercises/concepts/tags |
| Stored in Neo4j as KnowledgeNodes | ✅ Working | `source_ref STARTS WITH 'curated:'` |
| `libraryBooks` GraphQL query | ✅ Working | Filters: category, search, limit |
| Frontend library page with live Neo4j data | ✅ Working | Replaced static TypeScript file |
| Category filtering | ✅ Working |  |
| Book detail with chapters, exercises, analysis | ✅ Working |  |
| Tag normalization (70+ aliases) | ✅ Working | English/Spanish → canonical Spanish IDs |
| Static TS fallback (`curated-books.ts`) | ✅ Kept | Useful for SSR/tests without DB |

---

### 5.4 Chat with RAG

| Feature | Status | Notes |
|---|---|---|
| Conversational AI (Gemini) | ✅ Working |  |
| RAG context injection | ✅ Working | 3 parallel ops: history + vector search + persistence |
| Session management (create/list/delete) | ✅ Working |  |
| User memory injection into system prompt | ✅ Working | UserMemory summary prepended |
| User-scoped vector search | ✅ Working | User's private nodes searched first |
| Image + PDF attachments | ✅ Working | Base64 data-URI passed to Gemini multimodal |
| Link attachments | ✅ Working |  |
| Quick replies (suggested follow-ups) | ✅ Working |  |
| Real-time streaming (subscription) | ✅ Working | WebSocket via Socket.IO |
| Tool calls (agent actions) shown in UI | ✅ Working | `AgentActionGQL` list in response |
| Content generation mode | ✅ Working | `contentGeneration: true` uses `content_model_name` |
| LangSmith tracing | ✅ Working (optional) | Set `LANGCHAIN_TRACING_V2=true` |
| Azure OpenAI as alternative provider | ✅ Working | `AI_PROVIDER=azure_openai` |
| WhatsApp integration | ❌ Removed | Routes/services deleted in simplification refactor; Meta credentials no longer in config |

---

### 5.5 User Memory & Personalization

| Feature | Status | Notes |
|---|---|---|
| UserMemory node per user | ✅ Working | summary, interests, knowledge_gaps, learning_style |
| Auto-update memory from sessions | ✅ Working | Async after each chat turn |
| Force-refresh memory mutation | ✅ Working | `refreshUserMemory` — scans last 5 sessions |
| Recommendations via graph traversal | ✅ Working | Follows edges from user-owned nodes to neighbors |
| Recommendations via interest matching | ✅ Working | Combines with UserMemory.interests |
| Onboarding → workspace creation | ✅ Working | `personalizeUser` mutation; creates workspaces + seed nodes |
| User stats (owned nodes, sessions) | ✅ Working |  |
| Profile types: estudiante / aprendiz | ✅ Working | Affects onboarding questions and system prompt |

---

### 5.6 Spaced Repetition System (SRS)

| Feature | Status | Notes |
|---|---|---|
| SM-2 algorithm | ✅ Working | quality 1-4, ease factor, interval, reps |
| Create / delete decks | ✅ Working |  |
| Create / delete flashcards | ✅ Working |  |
| Review card (SM-2 update) | ✅ Working |  |
| Due cards queue | ✅ Working | ISO8601 date comparison |
| Due card count | ✅ Working | Badge in UI |
| AI generate flashcards from KnowledgeNode | ✅ Working | `generateFlashcardsFromNode` |
| Notes mode (Google Keep–style) | ✅ Working | color, pinned, archived, is_checklist, labels |
| `all_notes` flat view | ✅ Working | Search, label filter, archive toggle |
| Deck color customization | ✅ Working |  |

---

### 5.7 Study Agent & Planning

| Feature | Status | Notes |
|---|---|---|
| Study agent chat | ✅ Working | Dedicated system prompt, tool-first rule |
| Create study plan via chat | ✅ Working | Agent calls tools to create ActionPlan nodes |
| Generate content per task (quiz/lesson/flashcard) | ✅ Working | `generateTaskContent` (idempotent, caches result) |
| Record study outcome | ✅ Working | quiz score, flashcard count, duration |
| Adaptive content based on outcome | ✅ Working | `generateNextTaskContent` background task |
| Study notifications (insights, reminders) | ✅ Working | `study_notifications` query |
| Mark notifications read | ✅ Working |  |
| Task board (Kanban) | ✅ Working | `usePlanning.ts` (26 KB hook) |
| Week view / Calendar | ✅ Working | `WeekView.tsx`, `CalendarGrid.tsx` |
| BKT (Bayesian Knowledge Tracing) | ❌ Removed | `learning/` directory deleted in simplification refactor — was partial and not wired end-to-end |
| Mind map view | ⚠️ Partial | `MindMap.tsx` exists but limited interactivity |

---

### 5.8 Organizer Agent (Reflective Synthesis)

**Single-agent architecture** (sub-agent layer was removed in the simplification refactor on 2026-05-01):
- **Master organizer** (`organizer.py`) — reads context (interactions, hot nodes, notes, chat, tasks, full graph analysis, workspaces, past intent outcomes) and runs Phase 1 (UserModel synthesis) + Phase 2 (intents + signals).
- The previous parallel sub-agents (`books_agent`, `planning_agent`) and the `AgentSummary` bus were dropped — their value was specialized prompting that can be reabsorbed into the master prompt.

**Three reflection depths:**
- `lightweight` — 8 events + 4h cooldown (quick housekeeping)
- `medium` — triggered by significant events: `plan.created`, `task.completed`, `book.completed`, `knowledge.saved`, `plan.milestone`
- `deep` — once daily or `triggerDeepReflection`/`triggerAgentNetwork` mutation (full curation pass — dispatches all sub-agents)

| Feature | Status | Notes |
|---|---|---|
| `record_interaction()` — event logging | ✅ Done | Creates InteractionEvent nodes in Neo4j |
| Heat score decay on KnowledgeNode | ✅ Done | λ=0.099, ~7h half-life |
| Heat score decay on Workspace | ✅ Done | 40% weight multiplier |
| `ReflectionCounter` per user | ✅ Done | Tracks pending events, last reflection timestamp |
| Reflection trigger (threshold=8, cooldown=4h) | ✅ Done | lightweight depth |
| Significant-event medium-depth trigger | ✅ Done | plan.created, task.completed, book.completed, etc. |
| **`UserModel` node — persistent mental model** | ✅ Done | life_areas, current_focus, goals, blockers, patterns, frontier |
| **`get_or_create_user_model()` / `_persist_user_model()`** | ✅ Done | Incremental update, never rebuilt from scratch |
| **Deep context readers** | ✅ Done | `_read_notes_content`, `_read_chat_messages`, `_read_active_tasks` |
| **Phase 1 LLM — world model synthesis** | ✅ Done | Updates UserModel from full context |
| **Phase 2 LLM — actions + signals** | ✅ Done | Produces intents + FocusSignals |
| `create_agent_intents()` — persist to Neo4j | ✅ Done | status=pending |
| `apply_low_risk_intents()` — auto-apply | ✅ Done | All intent types + create_workspace_page |
| `approve_intent()` / `dismiss_intent()` | ✅ Done | Manual user control |
| **Multi-agent network** | ❌ Removed | Sub-agents (books_agent, planning_agent, agent_bus) deleted in simplification refactor — master organizer now handles all analysis directly |
| **`_dispatch_sub_agents()` — parallel sub-agent dispatch** | ❌ Removed | Sub-agents are gone |
| **`_read_full_graph_analysis()` — full structural graph traversal** | ✅ Done | Hubs, orphans, stale, type distribution |
| **`_read_workspaces_with_pages()` — workspaces + existing page titles** | ✅ Done | Prevents duplicate page creation |
| **`_read_past_intent_outcomes()` — self-observation loop** | ✅ Done | Agent reads own applied/dismissed/failed intents |
| **`create_workspace_page` intent type + executor** | ✅ Done | Scaffolds pages inside workspaces automatically |
| **Agent bus `AgentSummary` nodes** | ❌ Removed | Sub-agents deleted in simplification refactor |
| **`agentNetworkStatus` GQL query** | ❌ Removed | Debug-only — removed in simplification refactor |
| **`triggerAgentNetwork` GQL mutation** | ❌ Removed | Use `triggerDeepReflection` instead |
| **`useAgentNetwork.ts` frontend hook** | ❌ Removed | Hook deleted in simplification refactor |
| **`FocusSignal` nodes — timed notifications** | ✅ Done | Agent-chosen deliver_at (now/morning/evening/weekly) |
| **`queue_focus_signals()` / `get_focus_signals()`** | ✅ Done |  |
| **`LifeArea` nodes** | ✅ Done | Auto-detected clusters, `create_life_area` intent executor |
| **New intent executors** | ✅ Done | merge_nodes, create_synthesis_node, create_life_area, link_to_life_area, build_hierarchy, update_task_priority, update_task_due, deprecate_node, queue_focus_signal |
| GraphQL: `agentIntents` query | ✅ Done |  |
| GraphQL: `userModel` query | ✅ Done | Returns full UserModel |
| GraphQL: `focusSignals` query | ✅ Done | Returns pending signals ready for delivery |
| GraphQL: `lifeAreas` query | ✅ Done |  |
| GraphQL: `userInteractionStats` query | ✅ Done |  |
| GraphQL: `trackInteraction` mutation | ✅ Done |  |
| GraphQL: `approveIntent` / `dismissIntent` | ✅ Done |  |
| GraphQL: `triggerReflection` mutation | ✅ Done | lightweight depth |
| GraphQL: `triggerDeepReflection` mutation | ✅ Done | deep depth |
| GraphQL: `dismissFocusSignal` mutation | ✅ Done |  |
| Neo4j constraints | ✅ Done | UserModel, FocusSignal, LifeArea + indexes |
| Frontend hook `useOrganizerAgent.ts` | ✅ Done | useFocusSignals + useDismissFocusSignal added |
| `IntentPanel.tsx` component | ✅ Done | INTENT_ICONS expanded with 9 new types |
| **IntentPanel mounted in Sidebar** | ✅ Done | Between SidebarNav and SidebarFooter when !collapsed |
| **FocusSignal bell in Header** | ✅ Done | Due signals shown in notification dropdown with dismiss |
| **Bidirectional FocusSignal (response options)** | ✅ Done | Signals carry `response_options` (JSON array); Header renders tappable buttons; `respondToSignal` mutation updates GoalNode |
| **Interaction tracking callsites** | ✅ Done | 11 events wired across 5 files (see below) |
| **End-to-end tested** | ❌ Not done | Not deployed yet |

### 5.9 Goal Achievement Engine (`goal_engine.py`)

**Philosophy:** The agent's north star is helping users achieve their goals — not just organizing information.

**Architecture:**
- `GoalNode` — first-class Neo4j node with lifecycle: `vague → clarifying → clear → active → achieved/abandoned`
- **Clarification cycle** — 6 sequential questions (why, success_criteria, deadline, time_per_week, current_level, main_blocker), one per reflection cycle, delivered as bidirectional `FocusSignal` with tappable options
- **Plan generation** — when all 6 questions answered, LLM generates phases+tasks. If infeasible (hours don't fit deadline), sends recalibration signal instead
- **Implicit detection** — every deep reflection scans chat/tasks/notes for goals the user didn't explicitly state; auto-creates GoalNodes with `source=behavior`
- **Progress tracking** — counts done/total tasks in the linked plan; marks `achieved` at ≥95%
- **Signal effectiveness** — 24-72h window: marks `was_effective` on FocusSignals based on whether user acted on them

| Feature | Status | Notes |
|---|---|---|
| `GoalNode` Neo4j schema + constraints | ✅ Done | id unique, indexed by user_id + status |
| `create_goal` / `get_goal` / `get_user_goals` / `update_goal_field` | ✅ Done | Full CRUD |
| `run_clarification_cycle()` | ✅ Done | One question per reflection, skips if pending signal unanswered |
| `respond_to_signal()` | ✅ Done | Updates GoalNode field, advances step, triggers plan gen at step 6 |
| `_generate_plan_for_goal()` + `_persist_plan()` | ✅ Done | LLM → ActionPlan + PlanningTask nodes |
| `detect_implicit_goals()` | ✅ Done | LLM scans chat/tasks/notes, returns medium+ confidence goals |
| `update_goal_progress()` | ✅ Done | Counts done tasks in plan, marks achieved at ≥95% |
| `track_signal_effectiveness()` | ✅ Done | 24-72h window, marks `was_effective` on FocusSignal nodes |
| `_run_goal_engine_cycle()` in organizer | ✅ Done | Runs after every reflection cycle as `asyncio.create_task` |
| `GoalNodeGQL` type | ✅ Done | All fields exposed |
| `userGoals(userId, status)` query | ✅ Done | Filterable by status |
| `createGoal(title, rawStatement)` mutation | ✅ Done | Requires auth |
| `respondToSignal(signalId, responseValue, responseLabel)` mutation | ✅ Done | Requires auth |
| `FocusSignalGQL` updated with bidirectional fields | ✅ Done | `responseOptions`, `wasEffective`, `userResponse`, `respondedAt` |
| `GET_USER_GOALS`, `CREATE_GOAL`, `RESPOND_TO_SIGNAL` GQL ops | ✅ Done | In `operations.ts` |
| `useGoals.ts` frontend hook | ✅ Done | `useUserGoals`, `useCreateGoal`, `useRespondToSignal` |
| Header.tsx — response option buttons | ✅ Done | Rendered below signal message when `responseOptions` present |

**Wired event callsites:**
| Event | File |
|---|---|
| `book.opened` | `library/page.tsx` |
| `knowledge.viewed` | `library/[id]/page.tsx` — on node page load |
| `knowledge.saved` | `library/[id]/page.tsx` — after content edit |
| `task.created` | `planning/page.tsx` — after task creation |
| `task.completed` | `planning/page.tsx` — when status set to `done` |
| `task.updated` | `planning/page.tsx` — any other task update |
| `note.created` | `notes/page.tsx` — QuickCreate submit |
| `note.updated` | `notes/page.tsx` — any note update |
| `search.query` | `notes/page.tsx` — debounced search (non-empty) |
| `plan.created` | `plans/page.tsx` — after plan creation |
| `chat.message` | `ChatContainer.tsx` — on message send |

**Not yet wired (requires new UI components):**
`book.chapter.read`, `book.completed`, `workspace.visited`, `plan.milestone`

---

### 5.9 Daily Briefing & Serendipity

| Feature | Status | Notes |
|---|---|---|
| `daily_briefing` — AI morning summary | ✅ Working | headline, message, suggestion, mood, notes_due, active_plans |
| `serendipity` — random node rediscovery | ✅ Working | Picks random KnowledgeNodes for surface-level review |
| `quick_capture` — classify and route text | ✅ Working | AI classifies as note/task/reminder, creates entity |

---

### 5.10 Billing (Stripe)

| Feature | Status | Notes |
|---|---|---|
| Stripe webhook handler | ✅ Working | `/api/billing` endpoint |
| User subscription status in DB | ✅ Working | plan, subscription_status, current_period_end on User node |
| `userSubscription` GQL query | ✅ Working |  |
| `useBilling.ts` frontend hook | ✅ Working |  |
| Actual payment flow in UI | ⚠️ Partial | Backend ready, Stripe price IDs configured, UI flow unclear |

---

### 5.11 Files

| Feature | Status | Notes |
|---|---|---|
| File upload endpoint (`/api/files`) | ✅ Working |  |
| `useLibraryFiles.ts` frontend hook | ✅ Working |  |
| `FileCard` / `FileDetail` components | ✅ Working |  |
| Files tab in Library page | ✅ Working |  |
| File extraction into knowledge graph | ⚠️ Unclear | Upload exists but auto-extraction pipeline unclear |

---

### 5.12 Text-to-Speech

| Feature | Status | Notes |
|---|---|---|
| `/api/tts` endpoint | ✅ Working |  |
| `useTTS.ts` hook | ✅ Working |  |
| Used in study/lesson views | ✅ Working |  |

---

## 6. GraphQL Operations Reference

### Queries (read operations)
```
chatSessions(userId?)
chatHistory(sessionId)
knowledgeNodes(search?, nodeType?, sourceRef?, userId?, skip, limit)
knowledgeNode(id, userId?)
knowledgeStats(userId?)
libraryBooks(category?, search?, limit)
recommendations(userId, limit?)
userMemory(userId)
userStats(userId)
decks(userId)
allNotes(userId, search?, includeArchived?, label?)
deckCards(deckId)
dueCards(userId, deckId?, limit?)
dueCardCount(userId)
serendipity(userId, limit?)
dailyBriefing(userId, userName?)
studyNotifications(unreadOnly?, limit?)
taskContent(taskId)
agentIntents(userId, status?, limit?)         ← NEW
userInteractionStats(userId)                  ← NEW
entityTypes()
entityType(name)
entities(entityType?, skip, limit)
entity(id)
entityRelationships(id, direction?)
userSubscription(userId)
```

### Mutations (write operations)
```
# Chat
sendMessage(input)
deleteChatSession(sessionId)

# Extraction
extractText(input)
scrapeUrl(url, sourceRef?, visibility?)
processYoutube(url, visibility?)

# Knowledge
deleteKnowledgeNode(id)
updateKnowledgeNode(id, input)
rewriteKnowledgeContent(input)

# Personalization
personalizeUser(input)
recordInteraction(input)           ← OLD (viewed/saved/dismissed on nodes)
refreshUserMemory(userProfile)

# SRS
createDeck(name, description?, color?)
deleteDeck(deckId)
createFlashcard(deckId, front, back, sourceNodeId?)
updateNote(cardId, ...)
deleteFlashcard(cardId)
reviewCard(cardId, quality)
generateFlashcardsFromNode(nodeId, deckId, count?)

# Study
studyAgentMessage(input)
generateTaskContent(taskId, forceRegenerate?)
recordStudyOutcome(input)
markNotificationsRead()
quickCapture(text)

# Organizer Agent
trackInteraction(eventType, targetId?, targetType?, workspaceId?, durationMs?)  ← NEW
approveIntent(intentId)                                                           ← NEW
dismissIntent(intentId)                                                           ← NEW
triggerReflection()                                                               ← NEW

# Entity API
createEntityType(input)
updateEntityType(name, input)
deleteEntityType(name)
createEntity(input)
updateEntity(id, input)
deleteEntity(id)
createEntityRelationship(from, to, type)
deleteEntityRelationship(from, to, type)
```

---

## 7. Neo4j Data Model

```cypher
# Dynamic schema
(:EntityType {name, description, properties, created_at, updated_at})
(:EntityInstance:TypeLabel {id, entity_type, properties, created_at, updated_at, heat_score?, heat_updated_at?})

# Knowledge
(:KnowledgeNode {
  id,           # "book::atomic-habits" or UUID
  name,
  type,         # book | concept | entity | person | event | ...
  content,
  source_ref,   # "curated:..." | "youtube:ID" | free text
  embedding,    # 768-dim vector
  embedding_text,
  user_id?,     # null = public/global
  visibility,   # "public" | "private"
  heat_score,   # float, decays over time
  heat_updated_at,
  tags,         # JSON array
  # Book-specific:
  book_id, title, author, year, category, cover_gradient,
  pages, read_minutes, summary, overview, chapters, analysis,
  critiques, exercises, ai_context, insights
})
(:KnowledgeNode)-[:CONTAINS|PART_OF|RELATED_TO|REQUIRES|...]-(:KnowledgeNode)

# Chat
(:ChatSession {session_id, title, user_id, created_at, updated_at})
(:ChatMessage {id, role, content, timestamp})
(:ChatSession)-[:HAS_MESSAGE]->(:ChatMessage)

# Users
(:User {id, email, name, password_hash, google_id, picture, provider,
        tenant_id, role, profile_type, experience, interests, goals,
        plan, subscription_status, current_period_end, stripe_customer_id,
        phone_number, created_at, updated_at})
(:UserMemory {user_id, summary, interests, knowledge_gaps,
              learning_style, session_count, message_count, updated_at})
(:User)-[:OWNS]->(:KnowledgeNode)
(:User)-[:HAS_MEMORY]->(:UserMemory)

# SRS
(:Deck {id, user_id, name, description, color, created_at})
(:Flashcard {id, deck_id, front, back, ease_factor, reps, interval,
             due_date, created_at, last_reviewed_at, source_node_id,
             color, pinned, archived, is_checklist, labels, updated_at})
(:Deck)-[:CONTAINS]->(:Flashcard)

# Organizer Agent
(:InteractionEvent {id, user_id, event_type, target_id, target_type,
                    workspace_id, source, duration_ms, metadata, timestamp})
(:ReflectionCounter {user_id, pending, last_reflection, total_events, updated_at})
(:AgentIntent {id, user_id, type, title, description, risk,
               status, payload, created_at, updated_at})

# Vector index
CREATE VECTOR INDEX knowledge_embeddings IF NOT EXISTS
FOR (n:KnowledgeNode) ON (n.embedding)
OPTIONS {indexConfig: {`vector.dimensions`: 768, `vector.similarity_function`: 'cosine'}}
```

---

## 8. Frontend Pages

| Route | Page | Status |
|---|---|---|
| `/login` | Login (email + Google) | ✅ |
| `/register` | Sign up | ✅ |
| `/onboarding` | Profile type + interests + goals wizard | ✅ |
| `/personalizando` | "Building your workspace" loading screen | ✅ |
| `/dashboard` | Home dashboard (stats, briefing, quick actions) | ✅ |
| `/chat` | Chat with AI (RAG, streaming, attachments) | ✅ |
| `/study` | SRS decks, flashcard sessions, notifications | ✅ |
| `/planning` | Task board (Kanban, week, calendar) | ✅ |
| ~~`/knowledge`~~ | Removed in simplification refactor — use `/library` and the search palette | ❌ |
| `/library` | Book library (78 books from Neo4j) + files | ✅ |
| `/library/[id]` | Book detail page | ✅ |
| `/notes` | Google Keep–style notes | ✅ |
| `/notes/[id]` | Note detail | ✅ |
| `/plans` | Action/study plan management | ✅ |
| `/settings` | User preferences | ✅ |

---

## 9. Frontend Hooks

| Hook | What it does |
|---|---|
| `useChat.ts` | Chat sessions, send message, history, streaming |
| `usePlanning.ts` | Kanban board, task CRUD, drag-and-drop |
| `useLessons.ts` | Study plan, lessons, progress tracking |
| `useFlashcards.ts` | SRS decks, card CRUD, review queue |
| `useKnowledge.ts` | Knowledge node search, extraction |
| `useLibrary.ts` | `useLibraryBooks`, `useKnowledgeNodes`, `useKnowledgeNodeDetail`, `useKnowledgeStats`, `useDeleteKnowledgeNode`, `useUpdateKnowledgeNode` |
| `useLibraryFiles.ts` | File upload, listing, deletion |
| `useOrganizerAgent.ts` | `useAgentIntents`, `useIntentActions`, `useTrackInteraction`, `useFocusSignals`, `useDismissFocusSignal` |
| `usePlans.ts` | ActionPlan CRUD |
| `useRecommendations.ts` | Personalized recommendations |
| `useUserProfile.ts` | Onboarding data, profile type |
| `useWorkspace.ts` | Workspace CRUD |
| `useWorkspacePages.ts` | Workspace page CRUD |
| `useTTS.ts` | Text-to-speech playback |
| `useBilling.ts` | Stripe subscription status |
| `useWebSocket.ts` | Socket.IO real-time connection |
| `useIsMobile.ts` | Responsive detection |

---

## 10. Key Services Deep Dive

### `interactions.py` — Event Tracking
Every meaningful user action creates an `InteractionEvent` node. This feeds:
1. **Heat scores** — surface "hot" content (`_HEAT_LAMBDA = 0.099`, half-life ~7h)
2. **Reflection trigger** — fire organizer agent after 8 events with 4h cooldown
3. **Behavior patterns** — raw material for the reflective agent

**Important**: `record_interaction()` is <10ms (pure writes). The reflection cycle fires async and never blocks the user.

### `organizer.py` — Reflective Agent
Two-phase design:
1. `build_user_context()` — parallel fetch of interactions + hot nodes + workspaces
2. LLM synthesis — Gemini returns JSON array of proposed `AgentIntent` actions
3. Persist as `AgentIntent` nodes with `status=pending`
4. Auto-apply `risk=low` intents immediately; `risk=medium/high` wait for user approval

**Intent types**: `tag_node`, `link_nodes`, `create_workspace`, `move_to_workspace`, `surface_connection`, `archive_stale`

### `chat.py` — RAG Chat
On every message, 3 parallel operations run:
1. Fetch session history
2. Vector search (`minScore=0.65`, user-scoped first)
3. Persist user message to Neo4j

Then: build system prompt with UserMemory → call Gemini → persist reply → async memory update.

### `extraction.py` — Text → Graph
1. Classify content type (narrative / informative / universal) — temperature 0.1
2. Extract 5-20 nodes + typed relationships — temperature 0.3
3. Validate: both relationship endpoints must exist in the node list
4. MERGE in Neo4j + store embeddings (idempotent via `id` constraint)

### `srs.py` — Spaced Repetition (SM-2)
Cards have: `ease_factor` (starts 2.5), `reps`, `interval` (days), `due_date`.
Quality ratings: 1=Again (reset), 2=Hard (slow growth), 3=Good (normal), 4=Easy (accelerated).
Notes reuse the Flashcard schema with extra metadata: `color`, `pinned`, `archived`, `is_checklist`, `labels`.

### `enrich_books.py` — Book Pipeline
- Reads `scripts/book_catalog.json` (78 books)
- Generates content per book via Gemini: chapters, exercises, concepts, tags, overview, analysis
- Checkpoint/resume: `output/checkpoint.json` keyed by book ID, skips `"done"` entries
- Concurrency: `asyncio.Semaphore(4)` — empirically stays under Gemini rate limits
- Builds `graph_import.json` for Neo4j push
- `push_to_neo4j()`: UNWIND batching (100/query) + relationship grouping by type → 84× speedup vs naive

---

## 11. Environment Variables Required

```bash
# Required
NEO4J_URI=neo4j+s://...aura.io
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=...
GEMINI_API_KEY=...
JWT_SECRET=...

# Optional but commonly used
AI_PROVIDER=gemini                   # or "azure_openai"
AI_MODEL_NAME=gemini-2.0-flash
AGENT_MODEL_NAME=gemini-2.0-flash
CONTENT_MODEL_NAME=gemini-2.0-flash
EMBEDDING_MODEL=models/text-embedding-004
CORS_ORIGINS=http://localhost:3000

# Production
VERTEX_AI_PROJECT=...                # Replaces GEMINI_API_KEY on Cloud Run
VERTEX_AI_LOCATION=us-central1

# Billing
STRIPE_API_KEY=sk_live_...
STRIPE_WEBHOOK_SECRET=whsec_...
STRIPE_PRICE_PRO_MONTHLY=price_...
STRIPE_PRICE_PRO_YEARLY=price_...
APP_URL=https://...

# Observability (optional)
LANGCHAIN_API_KEY=...
LANGCHAIN_TRACING_V2=true
LANGCHAIN_PROJECT=latzu
```

---

## 12. What's Missing / Roadmap

Full vision + architecture: `docs/plans/2026-04-30-latzu-intelligence-platform.md`

### Phase 1 — Surface What's Built ✅ COMPLETE
| Item | Status | Notes |
|---|---|---|
| Mount `IntentPanel` in Sidebar | ✅ Done | Between nav and footer when expanded |
| FocusSignal bell in Header | ✅ Done | Due signals in notification dropdown with dismiss |
| `useFocusSignals` + `useDismissFocusSignal` hooks | ✅ Done | In `useOrganizerAgent.ts` |
| `GET_FOCUS_SIGNALS`, `DISMISS_FOCUS_SIGNAL`, `TRIGGER_DEEP_REFLECTION`, `GET_USER_MODEL` | ✅ Done | In `graphql/ai/operations.ts` |
| `FocusSignal`, `UserModel`, `LifeArea` TypeScript types | ✅ Done | In `graphql/types.ts` |
| `AgentIntentType` expanded with 9 new types | ✅ Done | merge_nodes, create_synthesis_node, etc. |
| **Deploy backend** | ❌ Pending | All agent GraphQL ops are local-only |
| **Wire 4 remaining events** | ❌ Pending | `book.chapter.read`, `book.completed`, `workspace.visited`, `plan.milestone` |

### Phase 2 — Planning Intelligence Agent ✅ COMPLETE
| Item | Status | Notes |
|---|---|---|
| `apps/ai/services/plan_health.py` | ✅ Done | Full scoring engine: score, status, velocity, projected completion |
| `PlanHealthGQL` type | ✅ Done | In `apps/ai/graphql/types.py` |
| `plan_health(planId)` + `all_plan_health(userId)` queries | ✅ Done | In `queries.py` |
| `refresh_plan_health(planId)` mutation | ✅ Done | In `mutations.py` |
| Neo4j constraints: PlanHealth | ✅ Done | unique id + plan/user indexes |
| Plan health auto-recompute on interactions | ✅ Done | `plan.created` + `task.completed` + `task.updated` |
| `PlanHealth` TypeScript types | ✅ Done | In `graphql/types.ts` |
| `GET_PLAN_HEALTH`, `GET_ALL_PLAN_HEALTH`, `REFRESH_PLAN_HEALTH` ops | ✅ Done | In `graphql/ai/operations.ts` |
| `usePlanHealth.ts` hook | ✅ Done | `useAllPlanHealth()` + `usePlanHealth(planId)` + `useRefreshPlanHealth()` |
| PlanCard health indicators | ✅ Done | Status badge + colored progress bar + recommendation text |
| Realistic goal enforcement | ✅ Via organizer | `plan.created` triggers medium reflection → LLM queues warning FocusSignal if overambitious |

### Phase 3 — Display Composer ✅ COMPLETE
| Item | Status | Notes |
|---|---|---|
| `useUserModel()` hook | ✅ Done | In `useOrganizerAgent.ts`, polls every 5min |
| `UserModel` TypeScript type | ✅ Done | Fixed to match actual backend fields (currentFocus, longTermGoals, etc.) |
| `GET_USER_MODEL` operation | ✅ Done | All fields including currentFocus, behaviorPatterns |
| `AgentInsightCard` component | ✅ Done | Shows currentFocus + due signals + at-risk plans |
| Mounted in dashboard (right column, top) | ✅ Done | Above DailyBriefing |
| Full DashboardState node + LLM composer | ❌ Pending | Current version reads existing nodes directly without LLM |

### Phase 4 — Notification Service ✅ COMPLETE
| Item | Status | Notes |
|---|---|---|
| Background 60s poller | ✅ Done | `apps/ai/services/notification_poller.py` |
| Socket.IO user rooms | ✅ Done | `connect` joins `user_{user_id}` room |
| Poller started in lifespan | ✅ Done | `main.py` lifespan starts/stops poller |
| Frontend `focus_signal` listener | ✅ Done | `useWebSocket.ts` adds to eventStore.notifications |
| WhatsApp delivery | ❌ Pending | existing Meta credentials + `/api/whatsapp` route |
| Signal effectiveness learning | ❌ Pending | act_rate per signal type → calibrates frequency |

### Phase 5 — Compounding Intelligence
| Item | Notes |
|---|---|
| SignalEffectiveness profiling | 7-day rolling window, per signal type |
| PreferredContactWindow | timing optimization from response patterns |
| Capacity model | real work capacity extracted from behavior patterns |
| Cross-plan conflict detection | detect overloaded simultaneous goals |
| Plan recovery suggestions | auto-generated micro-plans for derailing plans |

### Phase 6 — Global Search ✅ COMPLETE
| Item | Status | Notes |
|---|---|---|
| `SearchResultItemGQL` type | ✅ Done | `apps/ai/graphql/types.py` |
| `global_search` query | ✅ Done | 5 parallel Neo4j searches: knowledge, books, notes, plans, chat sessions |
| `SearchResultItem` TS type | ✅ Done | `src/graphql/types.ts` |
| `GLOBAL_SEARCH` GQL operation | ✅ Done | `src/graphql/ai/operations.ts` |
| `useGlobalSearch` hook | ✅ Done | 250ms debounce, localStorage recent items (max 8) |
| `CommandPalette` component | ✅ Done | `src/components/search/CommandPalette.tsx` — grouped results, keyboard nav |
| Cmd+K global shortcut | ✅ Done | Layout-level keydown listener, toggles palette |
| Header search button wired | ✅ Done | Calls `onSearchClick` → opens palette |
| Keyboard navigation | ✅ Done | ↑↓ navigate, Enter open + add to recents, Esc close |
| Recent items | ✅ Done | localStorage `latzu:recent_items`, shown when query is empty |
| Result grouping by type | ✅ Done | knowledge / book / note / plan / chat with icons + colors |

### Phase 7 — Deep Onboarding + Workspace Agent ✅ COMPLETE
| Item | Status | Notes |
|---|---|---|
| New `OnboardingData` type | ✅ Done | `src/types/user.ts` — motivations, activeAreas, personality, aiPersonality, vision90 |
| 7-step onboarding UI | ✅ Done | `src/app/(auth)/onboarding/page.tsx` — full multiple-choice rewrite |
| `OnboardingPreviewGQL` types | ✅ Done | `apps/ai/graphql/types.py` — ProposedPage/Workspace/Task |
| `generate_onboarding_preview` mutation | ✅ Done | LLM generates workspace proposal from answers |
| `onboarding_preview.py` service | ✅ Done | Builds rich prompt, calls `generate_json`, returns structured preview |
| Preview page | ✅ Done | `src/app/(auth)/onboarding/preview/page.tsx` — editable workspaces/pages, personality badges |
| "Armando tu espacio" page | ✅ Done | `src/app/(auth)/personalizando/page.tsx` — dynamic steps from preview data |
| Workspace organizer backend | ✅ Done | `apps/ai/services/workspace_organizer.py` — suggestions + instruction modes |
| `WorkspaceSuggestionGQL` / `WorkspaceOrganizeResultGQL` | ✅ Done | New GQL types |
| 3 workspace agent mutations | ✅ Done | `getWorkspaceSuggestions`, `organizeWorkspaceInstruction`, `applyWorkspaceSuggestion` |
| `WorkspaceAgent` component | ✅ Done | `src/components/workspace/WorkspaceAgent.tsx` — slide-in panel with 2 tabs |
| Workspace page wired | ✅ Done | "Organizar con IA" button in workspace header |
| Personalize API updated | ✅ Done | `/api/user/personalize/route.ts` passes all new fields |
| Personalization service updated | ✅ Done | System prompt reads preview + personality data |

### Other Pending
| Item | Notes |
|---|---|
| Password reset flow | No forgot-password endpoint or email sending |
| Email verification | Users can register with any email, no verification |
| Payment flow UI | Stripe backend ready, checkout UI incomplete |
| BKT wired to all task types | Partial integration with study outcomes |
| Token refresh / auto-renew | User gets logged out when JWT expires |

---

## 13. Deployment

**Cloud Run** (Google Cloud):
- Single container: `Dockerfile` builds the unified FastAPI app
- Script: `bash scripts/deploy.sh` → `gcloud builds submit` + `gcloud run deploy`
- Deployed URL: `https://latzu-api-610441107033.us-central1.run.app`
- Port: 8080 (Cloud Run default, remapped from internal 8000)

**Frontend**:
- Presumably Vercel or similar (not in this repo)
- Points Apollo Client at the Cloud Run URL

**When you deploy, these new things go live:**
- `agentIntents` query
- `userInteractionStats` query
- `trackInteraction`, `approveIntent`, `dismissIntent`, `triggerReflection` mutations
- New Neo4j constraints for `InteractionEvent`, `AgentIntent`, `ReflectionCounter`

---

## 14. Known Quirks & Non-Obvious Behavior

1. **`WITH a, row` between MATCH clauses** in relationship CYPHERs — required to prevent CartesianProduct and enable index lookup. Never remove it.

2. **JSON string arrays in Neo4j** — `tags`, `chapters`, `exercises`, `insights`, `critiques` on book KnowledgeNodes are stored as JSON strings (not native Neo4j lists). Use `json.loads()` / `_parse()` before using them. This survives `MERGE +=` correctly; native lists don't.

3. **Strawberry snake_case → camelCase** — Python `cover_gradient` becomes `coverGradient` in GraphQL SDL automatically. Frontend operations and TypeScript types must use camelCase.

4. **Merged GraphQL schema** — `apps/main.py` uses `strawberry.merge_types("Query", [EntityQuery, AIQuery])`. If you add a new query/mutation, it goes in `apps/api/graphql/` (entity) or `apps/ai/graphql/` (AI), not in main.py.

5. **`asyncio.create_task` for reflection** — only works inside a running event loop. If you call `record_interaction()` from a script (not a request context), the reflection task won't be created. Use `asyncio.run(run_reflection_cycle(user_id))` directly instead.

6. **Neo4j Aura free tier** — max 10 concurrent connections, ~10-50ms per round trip. Always use UNWIND batching for bulk operations. Never use N+1 patterns.

7. **Book pipeline checkpoint** — `scripts/output/checkpoint.json` — if you need to regenerate books, either delete the checkpoint or use `--regen-output` flag on `enrich_books.py`.

8. **`record_interaction` name collision** — there are TWO interaction mutations: the old `recordInteraction` (tracks viewed/saved/dismissed on KnowledgeNodes via `apps.ai.services.memory`) and the new `trackInteraction` (full event logging via `apps.ai.services.interactions`). The new one is more powerful. Eventually migrate all callsites to `trackInteraction`.

---

## 15. Session Startup Checklist

When starting a new build session, always check:

- [ ] Is the backend deployed? (`bash scripts/deploy.sh` if changes are pending)
- [ ] Check for pending tasks (`/task-list` or look at what's "not done" in Section 12)
- [ ] If working on new AI feature → read `apps/ai/services/llm.py` to use correct provider abstraction
- [ ] If adding a new GQL field → add to types.py → queries.py or mutations.py → operations.ts → types.ts
- [ ] If adding Neo4j schema → add constraint to `core/db.py:ensure_constraints()`
- [ ] If adding frontend feature → add hook in `src/hooks/` + component in `src/components/`
