# Latzu Intelligence Platform — Deep Dive

**Date:** 2026-05-01  
**Scope:** Complete technical and conceptual explanation of every agent, service, data node, and frontend component built during the intelligence platform implementation.

---

## The Fundamental Idea

Most software is a tool you operate. You open it, click things, get output, close it. Latzu is designed to invert that relationship. The platform observes everything you do — every note you write, every task you complete, every book you open, every question you ask the AI — and uses that signal to understand your goals, your habits, and where you're stuck. Then it acts on that understanding without being asked.

The shift sounds subtle. In practice it's the difference between a dashboard that shows you everything equally (you decide what matters) and a system that has read all your notes, tracked your behavior for weeks, and is now telling you: *the one thing you should do today is X, and here's why.*

That is what was built.

---

## Architecture Overview

Four specialized services communicate through a single shared layer: the Neo4j graph. No service calls another directly. They all read from and write to the graph. The graph is both the data store and the inter-agent communication protocol.

```
┌─────────────────────────────────────────────────────────────────────┐
│                         SHARED NEO4J GRAPH                           │
│                                                                       │
│  UserModel · LifeArea · PlanHealth · AgentIntent · FocusSignal       │
│  KnowledgeNode · ActionPlan · PlanningTask · InteractionEvent         │
│  ReflectionCounter · UserMemory · ChatSession · Workspace             │
└──────────┬──────────────┬────────────────┬──────────────┬────────────┘
           │              │                │              │
   ┌───────┴──────┐ ┌─────┴──────┐ ┌──────┴──────┐ ┌────┴───────────┐
   │  Organizer   │ │  Planning  │ │   Display   │ │ Notification   │
   │    Agent     │ │Intelligence│ │  Composer   │ │   Service      │
   └──────────────┘ └────────────┘ └─────────────┘ └────────────────┘
   Understands you.  Scores your    Surfaces what    Delivers signals
   Curates your      plans. Detects  matters right    at the right
   knowledge. Writes risk. Tracks    now on the       moment via
   UserModel.        velocity.       dashboard.       Socket.IO.
```

Every user action enters the system as an `InteractionEvent`. The Organizer reads those events, thinks, and writes back: a richer `UserModel`, new `AgentIntent` nodes, queued `FocusSignal` nodes. The Planning Intelligence reads `UserModel` + task data and writes `PlanHealth` nodes. The Display Composer reads `UserModel` + `PlanHealth` + `FocusSignal` and surfaces the most relevant information on the dashboard. The Notification Service polls `FocusSignal` and pushes them through Socket.IO at the right time.

---

## Part 1 — The Interaction System

**File:** `apps/ai/services/interactions.py`

Everything starts with `record_interaction()`. This function is called every time a user does something meaningful on the platform. It runs in under 10ms and never blocks the user's action.

### Event taxonomy

Eleven events are currently wired to call sites in the frontend:

| Event | Weight | Where fired |
|---|---|---|
| `book.opened` | 1.0 | `library/page.tsx` when user opens a book |
| `knowledge.viewed` | 1.0 | `library/[id]/page.tsx` on node page load |
| `knowledge.saved` | 3.0 | `library/[id]/page.tsx` after content edit |
| `task.created` | 2.0 | `planning/page.tsx` after task creation |
| `task.completed` | 4.0 | `planning/page.tsx` when status → done |
| `task.updated` | 1.0 | `planning/page.tsx` any other task update |
| `note.created` | 2.5 | `notes/page.tsx` on QuickCreate submit |
| `note.updated` | 1.5 | `notes/page.tsx` on any update |
| `search.query` | 0.5 | `notes/page.tsx` debounced non-empty search |
| `plan.created` | 3.0 | `plans/page.tsx` after plan creation |
| `chat.message` | 1.5 | `ChatContainer.tsx` on message send |

The weight number represents how much that action boosts the "heat score" of the target node. Completing a task (weight 4.0) or saving knowledge (3.0) signals deep engagement. Searching (0.5) signals curiosity but shallow commitment.

### Heat scores

Every `KnowledgeNode` and `Workspace` in the graph carries a `heat_score`. When an interaction event targets a node, its heat score is updated using exponential decay:

```
new_heat = current_heat × e^(−λ × hours_elapsed) + weight
```

Where λ = 0.099, giving a half-life of approximately 7 hours. A node you touched yesterday has decayed to half its heat. A node you haven't touched in three days is nearly cold. This creates a natural "recency surface" that the Organizer Agent reads to understand what the user has been focused on recently.

### Reflection triggers

After recording each event, the system decides whether to wake the Organizer Agent:

1. **Threshold trigger**: When the user accumulates 8 new events since the last reflection cycle AND at least 4 hours have passed, a `lightweight` reflection is queued as a background asyncio task.

2. **Significant event trigger**: When specific high-signal events fire (`plan.created`, `task.completed`, `book.completed`, `knowledge.saved`, `plan.milestone`), a `medium` depth reflection is queued immediately, bypassing the threshold.

3. **Plan health trigger**: When `plan.created` or `task.completed` fires with a valid target ID, the plan health service is also invoked asynchronously to recompute the plan's score.

All reflection cycles run as `asyncio.create_task()` — they are completely non-blocking. The user's action returns immediately. The agent catches up in the background.

---

## Part 2 — The Organizer Agent

**File:** `apps/ai/services/organizer.py`

The Organizer Agent is the brain of the system. Its job is to understand the user as a whole person — not just their recent activity, but their goals, their work patterns, their knowledge frontiers, and where they are stuck — and then act on that understanding.

### Three reflection depths

The agent has three operational modes, each reading more data and thinking more deeply:

**Lightweight (triggered every ~8 events, 4h cooldown):**
- Reads 40 recent interaction events (last 48h)
- Reads 15 hot knowledge nodes
- Reads existing UserModel (from previous cycles)
- Reads 20 workspaces
- Does NOT read notes text, chat messages, or task content
- Fast, cheap, frequent
- Produces incremental UserModel updates + housekeeping intents

**Medium (triggered on significant events):**
- Reads 100 recent interaction events (last 7 days)
- Reads 30 hot knowledge nodes
- Reads up to 30 notes with full text (first 400 chars each)
- Reads up to 50 recent chat messages
- Reads up to 40 active tasks with status + content
- More expensive, triggered by things that matter
- Produces richer UserModel + targeted focus signals

**Deep (once daily or manual trigger):**
- Reads 100 recent interaction events (last 7 days)
- Reads 60 notes with full text
- Reads up to 200 chat messages
- Reads all active tasks
- Reads 30 hot nodes
- Full picture — the agent sees everything
- Produces the most comprehensive UserModel update and the highest-quality intents

### Two-phase LLM synthesis

Each reflection cycle runs two sequential LLM calls. Separating them prevents shallow output.

**Phase 1 — World Model Synthesis**

The first LLM call receives the full context and is instructed to update the persistent `UserModel`. It cannot produce actions yet. Its only job is to think.

The system prompt instructs the LLM to:
- Analyze the full context deeply
- Be honest about patterns that hurt the user's progress
- Merge with the existing model (not replace it)
- Return a JSON object with 10 specific fields

The returned model has these fields:
- `life_areas` — detected clusters of activity (e.g., "Programming", "Health", "Language Learning")
- `current_focus` — what the user is most actively working on right now
- `long_term_goals` — ultimate objectives extracted from notes, chat, and tasks
- `momentum_topics` — topics with growing engagement in recent activity
- `stale_areas` — once-active areas that have gone quiet
- `blockers` — specific obstacles to stated goals
- `behavior_patterns` — HOW the user works (e.g., "starts many projects, rarely finishes", "most productive on weekday mornings")
- `knowledge_frontier` — topics at the boundary of current understanding
- `graph_health` — assessment of the knowledge graph: `fragmented | growing | healthy | stale`
- `key_observations` — 3-5 specific, actionable insights from this cycle

The `key_observations` are extracted and passed to Phase 2 as distilled context. This is critical — the first LLM call crystallizes what matters, and the second acts from that clarity.

**Phase 2 — Action Synthesis**

The second LLM call receives the updated world model, the key observations, available node IDs, workspace IDs, and active tasks. It is instructed to produce two kinds of output: graph intents and focus signals.

Graph intents are proposed changes to the knowledge graph. Focus signals are messages to deliver to the user.

The Phase 2 prompt gives the LLM access to actual node IDs (from hot nodes). This is deliberate — the LLM cannot invent node IDs it hasn't been shown. Every intent references real, existing data.

### Agent Intents

An `AgentIntent` is a proposed change to the knowledge graph. The agent produces them. The user decides whether to apply them.

Currently supported intent types, each with an executor function:

| Intent type | What it does | Default risk |
|---|---|---|
| `tag_node` | Add a semantic tag to a KnowledgeNode | low |
| `link_nodes` | Create a relationship between two nodes | low |
| `create_workspace` | Create a new workspace for a cluster of nodes | medium |
| `move_to_workspace` | Move a node into a specific workspace | low |
| `surface_connection` | Highlight a non-obvious connection between nodes | low |
| `archive_stale` | Archive a node that hasn't been touched in months | medium |
| `merge_nodes` | Merge two semantically duplicate nodes into one | high |
| `create_synthesis_node` | Create a new node that synthesizes ideas from multiple sources | medium |
| `create_life_area` | Create a new LifeArea cluster for a detected theme | low |
| `link_to_life_area` | Link a node to an existing LifeArea | low |
| `build_hierarchy` | Restructure a flat set of nodes into a parent-child hierarchy | medium |
| `update_task_priority` | Change a task's ABCDE priority based on behavior patterns | medium |
| `update_task_due` | Adjust a task's due date based on capacity analysis | medium |
| `deprecate_node` | Mark a node as outdated without deleting it | medium |
| `queue_focus_signal` | Queue a focus signal for later delivery | low |

**Auto-application**: All intents with `risk = "low"` are applied automatically without user confirmation (via `apply_low_risk_intents()`). Medium and high-risk intents appear in the `IntentPanel` sidebar for the user to review.

### The UserModel — persistent memory across sessions

The `UserModel` is the most important node in the system. There is exactly one per user. It is never rebuilt from scratch — it is incrementally updated on every reflection cycle, using the existing model as a starting point and adding/refining understanding.

This is the key design decision that makes the system improve over time. On day 1, the UserModel is mostly empty. On day 30, after dozens of reflection cycles across all three depths, it contains a rich, accurate picture of who the user is, what they care about, how they work, and what is blocking them.

Fields stored in Neo4j:
```
UserModel {
  user_id,
  life_areas,          # JSON array of area objects with node_ids
  current_focus,       # string — most active current work
  long_term_goals,     # JSON array of goal strings
  momentum_topics,     # JSON array of growing-engagement topics
  stale_areas,         # JSON array of faded areas
  blockers,            # JSON array of obstacle strings
  behavior_patterns,   # JSON array of pattern strings
  knowledge_frontier,  # JSON array of frontier topics
  graph_health,        # health assessment string
  model_version,       # integer, incremented on each update
  last_deep_reflection,# timestamp of last deep cycle
  updated_at
}
```

### FocusSignals — timed messages to the user

A `FocusSignal` is a message the agent decides to send to the user, at a time the agent decides.

The agent picks semantic delivery timing:
- `"now"` → convert to current timestamp (deliver immediately)
- `"morning"` → convert to next 8:00 AM
- `"evening"` → convert to next 8:00 PM
- `"weekly"` → convert to next Sunday 9:00 PM

The `_compute_deliver_at()` function converts these semantic labels to concrete ISO8601 UTC timestamps. The Notification Service then just polls for signals where `deliver_at <= now`.

Signal types reflect the agent's intent:
- `insight` — something interesting the agent noticed
- `reminder` — something the user said they'd do and hasn't
- `action` — a specific next step the agent recommends
- `nudge` — gentle encouragement
- `celebration` — acknowledgment of progress
- `redirect` — the user is spending time in the wrong area

Example signal the agent might produce after analyzing a user who created a "Learn Spanish" plan 3 weeks ago but hasn't touched it:

> "Tu plan de español lleva 18 días sin actividad. La semana pasada completaste 4 tareas de tu plan de programación. Considera retomar el español aunque sea 15 minutos hoy."
> Delivery: "morning"

### LifeArea nodes

LifeAreas are the agent's interpretation of the major clusters of the user's life. They are not defined by the user — they emerge from the agent's analysis of behavior patterns, note content, and knowledge graph structure.

Each `LifeArea` node:
- Has a `name` (e.g., "Desarrollo Profesional", "Salud y Bienestar")
- Links to the `KnowledgeNode` nodes that belong to it via `CONTAINS` relationships
- Has a `confidence` score (0.0–1.0) reflecting how certain the agent is about this cluster
- Has a `last_active` timestamp

The `create_life_area` intent executor creates these nodes. The `link_to_life_area` executor adds nodes to existing areas. Over time, the LifeArea graph becomes a high-level map of the user's intellectual and practical life.

---

## Part 3 — The Planning Intelligence

**File:** `apps/ai/services/plan_health.py`

The Planning Intelligence is a deterministic scoring service (no LLM calls). It reads an `ActionPlan` and all its `PlanningTask` nodes, computes a health score from 0 to 100, and persists a `PlanHealth` node linked to the plan.

### Scoring algorithm

```
score = 100.0
risk_factors = []

# Penalty 1: No tasks
if total_tasks == 0:
    score -= 15

# Penalty 2: Behind schedule (deadline-aware)
if has_deadline and expected_pct > 5:
    behind = expected_pct - completion_pct
    if behind > 10:
        penalty = min(40, behind × 0.7)   # max 40 points
        score -= penalty

# Penalty 3: Inactivity
if days_since_activity > 14:
    penalty = min(35, days_since_activity × 1.5)  # max 35 points
    score -= penalty
elif days_since_activity > 7:
    score -= 10

# Penalty 4: Imminent deadline + low completion
if days_remaining < 3 and completion_pct < 80:
    score -= 20

score = clamp(score, 0, 100)
```

Status thresholds:
- `>= 75` → `on_track`
- `>= 50` → `at_risk`
- `>= 25` → `derailing`
- `< 25` → `abandoned`

### Expected pace calculation

The "expected pace" is the key insight. If a user created a plan with a 60-day deadline, and 45 days have passed (75% of time elapsed), the expected completion percentage is 75%. If they're only at 30%, they're 45 percentage points behind — the health score takes a major hit.

```python
total_days = (due_date - created_at).days
elapsed_days = (now - created_at).days
expected_pct = (elapsed_days / total_days) × 100
```

### Projected completion

The service also computes a forward-looking projection based on recent velocity:
```
velocity = tasks completed in last 7 days
weeks_to_finish = (total_tasks - done_tasks) / velocity
projected_date = now + timedelta(weeks=weeks_to_finish)
```

If velocity is zero (nothing done in 7 days), no projection is computed — the plan is considered stalled.

### Auto-recompute triggers

Plan health is recomputed automatically when:
- `plan.created` fires — immediately computes baseline (usually 0 tasks, sets score ~85)
- `task.completed` fires — looks up the task's `planId` from Neo4j, recomputes that plan
- `task.updated` fires — same
- Manual `refresh_plan_health(planId)` mutation — force recompute

### Frontend surface

In `plans/page.tsx`, every `PlanCard` now receives the plan's health data from `useAllPlanHealth()`. The hook queries `all_plan_health(userId)` and returns a dictionary keyed by `planId` for O(1) lookups.

Visual changes to PlanCard:
- A colored badge appears when status is `at_risk`, `derailing`, or `abandoned` (hidden when `on_track` to avoid noise)
- The progress bar color reflects health: emerald for on_track, amber for at_risk, red for derailing
- A one-line recommendation text appears below the progress bar (e.g., "Aumenta tu ritmo para mantenerte en el plan")

---

## Part 4 — The Notification Service

**File:** `apps/ai/services/notification_poller.py`  
**Wire-up:** `apps/main.py` lifespan

The Notification Service is a background asyncio task that starts when the FastAPI application boots and runs continuously until shutdown.

### The polling loop

```python
async def _poll_loop(sio):
    while True:
        await _deliver_due_signals(sio)
        await asyncio.sleep(60)
```

Every 60 seconds, the poller queries Neo4j for FocusSignal nodes where `status = 'pending'` AND `deliver_at <= now`. For each due signal, it:

1. Reads the `user_id` from the signal node
2. Emits a `focus_signal` Socket.IO event to the room `user_{user_id}`
3. Updates the signal's status to `delivered` and records `delivered_at`

### Socket.IO rooms

When a user connects to the WebSocket, the backend now immediately joins them to a user-specific room:

```python
@sio.event
async def connect(sid, environ, auth):
    user_id = (auth or {}).get("userId", "anonymous")
    await sio.save_session(sid, {"user_id": user_id})
    if user_id != "anonymous":
        await sio.enter_room(sid, f"user_{user_id}")
```

The room name pattern `user_{user_id}` allows the poller to target signals to a specific user without needing to track individual socket session IDs. If the user has multiple browser tabs open, they all receive the signal simultaneously.

### Frontend delivery

In `useWebSocket.ts`, a listener for `focus_signal` events was added:

```typescript
const unsubSignal = websocket.on<FocusSignalPush>("focus_signal", (signal) => {
    addNotification({
        id: signal.id,
        type: "reminder",
        title: signal.type.charAt(0).toUpperCase() + signal.type.slice(1),
        message: signal.message,
        timestamp: new Date(),
        read: false,
    });
});
```

When a signal arrives via WebSocket, it is added to `useEventStore.notifications`, which increments the unread count shown in the Header bell badge.

### Dual delivery for reliability

FocusSignals are surfaced in two ways:

1. **Polling (GraphQL):** `useFocusSignals("pending")` in the Header queries the backend every 60 seconds and shows all signals where `deliver_at <= now` directly in the notification dropdown. This works even if the WebSocket connection was down when the signal was delivered.

2. **Push (WebSocket):** The notification poller pushes due signals via Socket.IO. This gives instant delivery for users who are actively using the app. The signal is marked `delivered` in Neo4j after the push, preventing it from appearing twice in the polling dropdown on the next refresh.

---

## Part 5 — The Display Composer

**Files:** `src/components/dashboard/AgentInsightCard.tsx`, `src/hooks/useOrganizerAgent.ts`

The Display Composer's job is to decide what the user needs to see right now. In the current implementation, it does this without an additional LLM call — it reads existing agent-produced nodes and assembles them.

### What it reads

1. **`UserModel.currentFocus`** — the Organizer Agent's assessment of what the user is most actively working on right now. This is a single string, updated on every reflection cycle.

2. **`PlanHealth` nodes** — specifically, plans with `status = 'at_risk' | 'derailing' | 'abandoned'`. These are the plans that need the user's attention. The card shows up to two of them.

3. **Due `FocusSignal` nodes** — signals where `deliver_at <= now` that haven't been dismissed yet. The card shows up to two of them inline.

4. **`UserModel.longTermGoals`** — when `currentFocus` is empty (the agent hasn't run yet), the card shows the user's first long-term goal as a reminder of what they're working toward.

### The AgentInsightCard component

The card appears at the top of the dashboard's right column, above `DailyBriefing`. It is deliberately minimal — it doesn't try to be comprehensive. Its job is to surface the 2-3 most important things at a glance.

Layout:
```
┌──────────────────────────────────────┐
│ ✦ Organizador IA              [↻]   │
├──────────────────────────────────────┤
│ Foco actual                          │
│ Preparando presentación para cliente │
│ el viernes                           │
├──────────────────────────────────────┤
│ 💡 Tu plan de inglés lleva 3 semanas │
│ sin actividad...              [×]   │
├──────────────────────────────────────┤
│ ⚠ En riesgo    Acelera: solo 2 días  │
│ restantes                   [Ver →] │
└──────────────────────────────────────┘
```

The card disappears entirely if the agent hasn't produced any output yet (all three data sources are empty). This happens for new users before the first reflection cycle completes.

---

## Part 6 — The Full Data Flow

Concrete example: a user creates a plan called "Aprender Rust en 90 días" with a 90-day deadline.

**T+0ms:** User clicks "Crear plan" in the Plans UI.
- `handleCreate()` in `plans/page.tsx` calls `createPlan(input)`
- Plan is saved to Neo4j as `(:EntityInstance:ActionPlan)`
- `track("plan.created", { targetId: planId })` fires (non-blocking)

**T+1ms (background):** `record_interaction("plan.created", planId)` executes.
- `InteractionEvent` node created in Neo4j
- Heat score updated on the plan node
- `plan.created` is in `SIGNIFICANT_EVENTS` → `run_reflection_cycle(user_id, depth="medium")` queued via `asyncio.create_task()`
- `plan.created` also triggers `compute_plan_health(planId)` via `asyncio.create_task()`

**T+50ms (background):** `compute_plan_health("plan-xyz")` runs.
- Fetches plan properties from Neo4j: dueDate = 90 days from now
- Fetches tasks: 0 tasks (just created)
- Score: 100 - 15 (no tasks) = 85
- Status: `on_track` (barely — no tasks is concerning but deadline is far)
- Persists `PlanHealth {id: "ph_plan-xyz", score: 85, status: "on_track", ...}`

**T+200ms (background):** Medium reflection cycle starts.
- `build_user_context(user_id, depth="medium")` runs — 5 parallel Neo4j queries
- Reads: 100 recent events, 30 hot nodes, UserModel, workspaces, memory summary
- Plus (medium depth): reads notes, chat messages, active tasks
- Total context assembled

**T+800ms (background):** Phase 1 LLM call (Gemini 2.0 Flash).
- Receives full context including the new plan
- Updates UserModel: adds "Programación en Rust" to `momentum_topics`
- Updates `current_focus`: "Comenzando proyecto de aprendizaje Rust"
- Adds observation: "Usuario creó plan ambicioso de 90 días para Rust sin experiencia previa en lenguajes de sistemas"

**T+1200ms (background):** Phase 2 LLM call.
- Receives updated world model + key observations
- Sees user has no prior Rust-related notes or tasks
- Produces intents:
  - `queue_focus_signal` (low risk) → message about realistic pacing for Rust
  - `create_life_area` (low risk) → "Programación Avanzada" life area
- Produces focus signals:
  - "Rust puede ser intenso al inicio. Considera fijar 45 minutos diarios en lugar de sesiones largas esporádicas." (delivery: "morning")

**T+1300ms (background):** Intent execution.
- `queue_focus_signal` intent auto-applied (risk: low)
- `FocusSignal` node created in Neo4j with `deliver_at = tomorrow_8am`
- `create_life_area` intent auto-applied
- `LifeArea {name: "Programación Avanzada"}` created
- Plan node linked to LifeArea via `CONTAINS`

**Next morning at 8:00 AM:** Notification poller runs.
- Queries: `MATCH (f:FocusSignal) WHERE f.status = 'pending' AND f.deliver_at <= $now`
- Finds the Rust signal
- Emits `focus_signal` event to room `user_{user_id}` via Socket.IO
- Updates signal: `status = 'delivered'`

**User opens Latzu at 8:05 AM:**
- WebSocket connection re-established → joins `user_{user_id}` room
- (Signal was already marked delivered, so WebSocket push won't re-fire)
- `useFocusSignals("pending")` GraphQL poll runs:
  - Signal is now `delivered` status, not `pending` → doesn't appear in dropdown
- `useAllPlanHealth()` loads plan health → shows `on_track` badge on plan card
- `AgentInsightCard` shows `current_focus = "Comenzando proyecto de aprendizaje Rust"`

---

## Part 7 — The Frontend Layer

### GraphQL operations

All AI service operations go through `src/graphql/ai/operations.ts` using the `aiClient` Apollo instance (port 8000, `/graphql`).

New operations added during this implementation:

| Operation | Type | Purpose |
|---|---|---|
| `GET_FOCUS_SIGNALS` | Query | Fetch pending signals for notification bell |
| `DISMISS_FOCUS_SIGNAL` | Mutation | Mark a signal dismissed |
| `TRIGGER_DEEP_REFLECTION` | Mutation | Manually fire a deep cycle |
| `GET_USER_MODEL` | Query | Fetch the full UserModel |
| `GET_PLAN_HEALTH` | Query | Fetch cached health for one plan |
| `GET_ALL_PLAN_HEALTH` | Query | Fetch health for all user plans |
| `REFRESH_PLAN_HEALTH` | Mutation | Force recompute one plan's health |

### Hooks

All agent-related hooks live in `src/hooks/useOrganizerAgent.ts` and `src/hooks/usePlanHealth.ts`:

| Hook | Returns | Poll interval |
|---|---|---|
| `useAgentIntents(status?)` | `intents[]`, `loading`, `refetch` | 60s |
| `useIntentActions()` | `approve`, `dismiss`, `triggerReflection` | — |
| `useFocusSignals(status?)` | `signals[]`, `loading`, `refetch` | 60s |
| `useDismissFocusSignal()` | `dismiss(signalId)`, `loading` | — |
| `useUserModel()` | `userModel`, `loading`, `error` | 5min |
| `useTrackInteraction()` | `track(eventType, opts)` | — |
| `useAllPlanHealth()` | `healthByPlanId`, `loading`, `refetch` | 5min |
| `usePlanHealth(planId)` | `health`, `loading`, `refetch` | — |
| `useRefreshPlanHealth()` | `refresh(planId)`, `loading` | — |

### Frontend components

| Component | Location | What it does |
|---|---|---|
| `IntentPanel` | `src/components/ai/IntentPanel.tsx` | Shows pending agent intents in the sidebar. Collapses/expands. Each card has Approve/Skip. |
| `AgentInsightCard` | `src/components/dashboard/AgentInsightCard.tsx` | Shows currentFocus + due signals + at-risk plans on the dashboard. |
| `Header` (updated) | `src/components/layout/Header.tsx` | Bell now shows `unreadCount + dueSignals.length`. Dropdown shows FocusSignals first, then system notifications. |
| `Sidebar` (updated) | `src/components/layout/Sidebar.tsx` | IntentPanel mounted between nav and footer (desktop only, hidden when collapsed). |
| `PlanCard` (updated) | `src/app/(dashboard)/plans/page.tsx` | Health badge, colored progress bar, recommendation text. |

### TypeScript types

All new types live in `src/graphql/types.ts`:

```typescript
// Agent intent
type AgentIntentType =
  | "tag_node" | "link_nodes" | "create_workspace" | "move_to_workspace"
  | "surface_connection" | "archive_stale" | "merge_nodes" | "create_synthesis_node"
  | "create_life_area" | "link_to_life_area" | "build_hierarchy"
  | "update_task_priority" | "update_task_due" | "deprecate_node" | "queue_focus_signal"

// Focus signal
type FocusSignalType = "reminder" | "insight" | "warning" | "milestone" | "suggestion"
type FocusSignalStatus = "pending" | "delivered" | "dismissed" | "snoozed"
interface FocusSignal { id, message, type, deliverAt, context, relatedNodeIds, actionPayload, status }

// User model
interface UserModel { userId, lifeAreas, currentFocus, longTermGoals, momentumTopics,
  staleAreas, blockers, behaviorPatterns, knowledgeFrontier, graphHealth, modelVersion,
  lastDeepReflection, updatedAt }

// Plan health
type PlanHealthStatus = "on_track" | "at_risk" | "derailing" | "abandoned"
interface PlanHealth { planId, userId, score, status, totalTasks, doneTasks,
  inProgressTasks, completionPct, daysRemaining, projectedCompletion,
  daysSinceActivity, riskFactors, recommendation, updatedAt }
```

---

## Part 8 — Neo4j Node Reference

New node types added during this implementation:

### UserModel
One per user. The persistent mental model. Updated on every reflection cycle.
```
(:UserModel {
  user_id,             # unique constraint
  life_areas,          # JSON string
  current_focus,
  long_term_goals,     # JSON string
  momentum_topics,     # JSON string
  stale_areas,         # JSON string
  blockers,            # JSON string
  behavior_patterns,   # JSON string
  knowledge_frontier,  # JSON string
  graph_health,
  model_version,
  last_deep_reflection,
  updated_at
})
```

### FocusSignal
One per message the agent wants to send. Lifecycle: pending → delivered → dismissed.
```
(:FocusSignal {
  id,                  # unique constraint
  user_id,             # indexed
  message,
  type,
  deliver_at,          # indexed — poller queries this
  context,
  related_node_ids,
  action_payload,
  status,
  delivered_at
})
```

### LifeArea
One per detected life cluster per user. Linked to KnowledgeNodes via CONTAINS.
```
(:LifeArea {
  id,
  user_id,             # indexed
  name,
  description,
  confidence,
  last_active,
  created_at
})
(:LifeArea)-[:CONTAINS]->(:KnowledgeNode)
```

### PlanHealth
One per ActionPlan. Cached health snapshot.
```
(:PlanHealth {
  id,                  # unique constraint ("ph_{plan_id}")
  plan_id,             # indexed
  user_id,             # indexed
  score,               # 0-100 float
  status,              # on_track | at_risk | derailing | abandoned
  total_tasks,
  done_tasks,
  in_progress_tasks,
  completion_pct,
  days_remaining,
  projected_completion,
  days_since_activity,
  risk_factors,        # JSON string
  recommendation,
  updated_at
})
(:EntityInstance:ActionPlan)-[:HAS_HEALTH]->(:PlanHealth)
```

### AgentIntent
Proposed graph change. Persisted so the user can review before applying.
```
(:AgentIntent {
  id,
  user_id,             # indexed
  type,                # the intent type string
  title,
  description,
  risk,                # low | medium | high
  status,              # pending | applied | dismissed | failed
  payload,             # JSON string with action-specific params
  created_at
})
```

---

## Part 9 — What Compounds Over Time

The most important property of this system is that it improves with every interaction. This is not an accident — it is the central design constraint.

**Reflection quality improves:** The first reflection cycle runs with an empty UserModel. By cycle 30, the world model has months of behavioral data. The LLM's ability to produce meaningful intents and signals depends on the richness of the UserModel. A richer model → more accurate observations → better intents → better signals.

**Plan health becomes meaningful:** On day 1, plan health is just "you have no tasks yet." After 2 weeks of tracking task completion patterns, it can say "based on your velocity this week, you'll finish in 22 days, which is 8 days before your deadline." The more data, the more precise the projection.

**Focus signals become personalized:** Early signals are generic. As the agent learns `behavior_patterns` (e.g., "most productive in the morning", "tends to abandon projects after initial excitement fades"), signals become precisely timed and specifically framed for how this user actually works.

**Life areas emerge:** On day 1, there are no LifeArea nodes. By day 60, the graph has 4-8 life areas, each containing 20-50 nodes, each linked to the user's patterns. This becomes the foundation for long-range goal analysis.

---

## Part 10 — What's Next

**Immediate:**
- Deploy backend so all features are accessible in production
- Wire remaining 4 event callsites: `book.chapter.read`, `book.completed`, `workspace.visited`, `plan.milestone`

**Short-term:**
- WhatsApp delivery for FocusSignals (Meta credentials + existing `/api/whatsapp` route)
- Signal effectiveness tracking: when a user acts on a signal (vs dismisses), record that to calibrate future signal frequency and type per user
- Capacity model: extract "how many tasks per week does this user actually complete?" from task history → use to validate plan timelines automatically

**Medium-term:**
- Cross-plan conflict detection: the agent flags when two simultaneous active plans exceed the user's demonstrated capacity
- Plan recovery suggestions: when a plan enters "derailing" status, the agent generates a set of recovery micro-tasks
- Full Display Composer with LLM: instead of just reading existing nodes, run a composer cycle that decides which of dozens of possible widgets to show on the dashboard and in what order, based on current focus

---

## File Map

```
Backend:
  apps/ai/services/organizer.py           ← Two-phase reflection engine
  apps/ai/services/interactions.py        ← Event recording + heat scores + triggers
  apps/ai/services/plan_health.py         ← Plan health scoring service
  apps/ai/services/notification_poller.py ← 60s background poller for FocusSignals
  apps/ai/graphql/types.py                ← PlanHealthGQL, FocusSignalGQL, UserModelGQL, LifeAreaGQL
  apps/ai/graphql/queries.py              ← plan_health, all_plan_health, focus_signals, user_model, life_areas
  apps/ai/graphql/mutations.py            ← refresh_plan_health, dismiss_focus_signal, trigger_deep_reflection
  apps/main.py                            ← Socket.IO rooms + poller startup
  core/db.py                              ← Neo4j constraints for all new node types

Frontend:
  src/graphql/ai/operations.ts            ← All GraphQL operation documents
  src/graphql/types.ts                    ← All TypeScript interfaces
  src/hooks/useOrganizerAgent.ts          ← useFocusSignals, useDismissFocusSignal, useUserModel, useTrackInteraction
  src/hooks/usePlanHealth.ts              ← useAllPlanHealth, usePlanHealth, useRefreshPlanHealth
  src/hooks/useWebSocket.ts               ← focus_signal Socket.IO listener
  src/components/ai/IntentPanel.tsx       ← Sidebar intent review panel
  src/components/dashboard/AgentInsightCard.tsx  ← Dashboard agent surface
  src/components/layout/Header.tsx        ← FocusSignal bell integration
  src/components/layout/Sidebar.tsx       ← IntentPanel mount
  src/app/(dashboard)/plans/page.tsx      ← PlanCard health indicators
```
