# Latzu Intelligence Platform — Complete Agent Architecture

**Date:** 2026-04-30  
**Status:** Vision + Implementation Plan  
**Scope:** Full agentic platform — Planning Intelligence, Display Composer, Notification Service, Feedback Loop

---

## The Core Idea

Most platforms are tools you operate. Latzu becomes an intelligence that operates for you.

The shift is fundamental:

| Today | Destination |
|---|---|
| User creates a plan | Agent evaluates if the plan is realistic, adjusts it |
| Dashboard shows all content equally | Agent decides what you need to see right now |
| User asks AI for help | Agent proactively surfaces what matters before you ask |
| Notifications are static reminders | Agent sends the right message at the right moment to the right channel |
| Knowledge graph grows passively | Agent continuously curates, merges, and structures it |

The user's job is to **live and work**. The platform's job is to make sure that work moves toward meaningful goals, at a realistic pace, with full awareness of where they are and what's next.

---

## The Grand Architecture

Four specialized agents communicate through a single shared layer: the Neo4j graph. Agents never call each other directly — they read from and write to the graph. The graph is both the data store and the communication protocol.

```
┌──────────────────────────────────────────────────────────────────┐
│                      SHARED NEO4J GRAPH                          │
│   UserModel · LifeArea · PlanHealth · DashboardState ·           │
│   AgentIntent · FocusSignal · KnowledgeNode · ActionPlan ·       │
│   InteractionEvent · ReflectionCounter · SignalEffectiveness      │
└───────────┬─────────────┬──────────────┬──────────────┬──────────┘
            │             │              │              │
    ┌───────┴──────┐ ┌────┴──────┐ ┌────┴──────┐ ┌────┴──────┐
    │  Organizer   │ │ Planning  │ │  Display  │ │Notification│
    │    Agent     │ │   Agent   │ │ Composer  │ │  Service   │
    └──────────────┘ └───────────┘ └───────────┘ └───────────┘
    Curates the       Manages        Decides what   Delivers
    knowledge graph   execution &    the user sees  signals to
    & mental model    realistic      right now      the user
                      goals
```

Every user action enters the system as an `InteractionEvent`. Every agent reads the graph, acts, and writes back. The system improves with every interaction.

---

## Agent 1 — Organizer Agent (existing, enhanced)

**Responsibility:** Understand the user deeply. Curate their knowledge graph. Produce the foundational mental model that all other agents depend on.

**Already built:**
- `UserModel` — persistent mental model (life areas, goals, patterns, blockers, frontier)
- Three reflection depths (lightweight / medium / deep)
- Knowledge graph curation (merge, synthesize, tag, link, create life areas)
- `FocusSignal` production with agent-chosen delivery timing
- 11 interaction event callsites feeding behavioral data

**How other agents depend on it:**
- Planning Agent reads `UserModel.behavior_patterns` to estimate realistic capacity
- Display Composer reads `UserModel.current_focus` + `LifeArea` nodes to decide what to surface
- Notification Service reads `FocusSignal` nodes produced by this agent

**The compounding effect:** The Organizer Agent is the only agent that writes `UserModel`. Every other agent reads it. This means every improvement in the Organizer makes every other agent smarter automatically.

---

## Agent 2 — Planning Intelligence Agent (new)

**Responsibility:** Ensure every user goal is realistic, every plan is executable, and every task moves toward something meaningful. Proactively manage the execution layer without waiting to be asked.

### 2.1 The Goal Hierarchy

The agent maintains a clear hierarchy from long-term aspiration to today's action:

```
Long-term Goals (from UserModel.long_term_goals)
    → Objectives (measurable, time-bound, extracted from plans)
        → ActionPlans (existing — study plan, project plan, etc.)
            → PlanningTasks (existing — concrete work items)
                → Today's Focus (agent-curated daily selection)
```

Every task must connect upward to a goal. Tasks without a goal connection are flagged as "floating" — the agent proposes linking them or archiving them.

### 2.2 Plan Health Scoring

The agent continuously scores every active plan:

```cypher
(:PlanHealth {
  plan_id,
  user_id,
  score,                    -- 0-100 composite score
  status,                   -- on_track | at_risk | derailing | abandoned
  completion_rate,          -- tasks_done / total_tasks
  pace_vs_expected,         -- 1.0 = perfect pace, 0.5 = half expected speed
  days_since_activity,      -- days since any task was touched
  projected_completion,     -- ISO8601 — estimated finish at current pace
  risk_factors,             -- JSON: ["overloaded", "no_activity", "unclear_tasks", "conflicting_plan"]
  updated_at
})
```

**Score formula:**
```
score = (completion_rate × 40) + (pace_vs_expected × 30) + (activity_recency × 20) + (goal_clarity × 10)
```

Status thresholds:
- 80–100 → `on_track`
- 60–79 → `at_risk` (yellow flag, no intervention yet)
- 40–59 → `derailing` (agent proposes help)
- 0–39 → `abandoned` (agent asks: is this still relevant?)

### 2.3 Realistic Goal Enforcement

When a user creates a plan, the Planning Agent runs immediately (medium-depth reflection):

1. Count tasks × estimated effort (inferred from task descriptions)
2. Read `UserModel.behavior_patterns` for real capacity: *"works in 20-min bursts, abandons plans after day 3"*
3. Check cognitive load from other active plans
4. Estimate realistic timeline based on pattern data

**Example:**
```
User creates: "Learn Machine Learning" — 40 tasks, due in 3 weeks
UserModel shows: average plan completion = 35%, works ~25 min/day on plans

Planning Agent output:
→ AgentIntent (medium risk):
  title: "Este plan tiene 40 tareas en 21 días"
  description: "Basado en tu ritmo histórico, completarías ~14 tareas. 
                ¿Lo ajustamos a 15 tareas realistas con una meta más alcanzable?"
  payload: { suggested_task_count: 15, suggested_duration_days: 45 }
```

The user can approve (plan gets adjusted), skip (keeps original), or ignore. The agent never blocks — it advises.

### 2.4 Daily Planning Intelligence

Every morning (or on first open of the day), the Planning Agent computes **Today's Focus**:

```
Inputs:
  - All active plans + their PlanHealth
  - Overdue tasks (urgency boost)
  - UserModel.current_focus (alignment with ongoing momentum)
  - UserModel.behavior_patterns (energy model — this user works better in the morning)
  - Upcoming deadlines (within 3 days)

Algorithm:
  For each task: score = urgency × relevance × energy_fit × goal_alignment
  Select top 3 tasks → Today's Focus
  Select 2 "quick wins" (tasks completable in <15 min) → momentum builders
```

This feeds directly into `DashboardState.priority_tasks` (see Display Composer).

### 2.5 Knowledge-Task Linking

The agent detects tasks that have no linked knowledge context and proposes connections:

```
Task: "Read chapter 5 — gradient descent"
Hot knowledge nodes: "neural networks", "backpropagation", "learning rate"

→ Intent (low risk):
  type: link_task_to_knowledge
  payload: { task_id: "...", node_ids: ["...", "...", "..."] }
```

When the user opens that task, they immediately see related knowledge — context is automatic, not manual.

### 2.6 The Conflict Detector

If two active plans simultaneously demand high cognitive effort:

```
Active plans:
  - "ML thesis" (score: 65, status: at_risk, high cognitive demand)
  - "Prepare for certification exam" (score: 72, at_risk, high cognitive demand)

→ FocusSignal:
  message: "Tienes 2 planes de alta exigencia cognitiva activos. 
            Estás progresando al 55% del ritmo esperado en ambos.
            Considera pausar uno para avanzar más en el otro."
  type: redirect
  delivery_timing: morning
```

### 2.7 Plan Recovery

When a plan hits `derailing` status:

```
→ FocusSignal (type: action, deliver_at: now):
  message: "Tu plan 'ML thesis' lleva 7 días sin actividad y está atrasado 40%.
            ¿Lo retomamos? Te propongo 3 tareas pequeñas para este fin de semana."

→ AgentIntent (low risk, auto-applied):
  type: create_synthesis_node
  payload: { 
    name: "Quick recovery plan — ML thesis",
    content: "3 tareas para retomar: ...",
    tags: ["thesis", "recovery", "weekend"]
  }
```

### 2.8 How Planning Agent Connects to Organizer Agent

They share the same graph. Communication happens through nodes:

```
Organizer writes → UserModel.behavior_patterns (capacity data)
Planning reads  → UserModel.behavior_patterns (to calibrate plans)

Planning writes → PlanHealth (execution state)
Organizer reads → PlanHealth (to inform FocusSignals about stale plans)

Both write     → AgentIntent (shown in IntentPanel to user)
Both write     → FocusSignal (delivered by Notification Service)
```

No API calls between agents. No coupling. The graph mediates everything.

---

## Agent 3 — Display Composer (new)

**Responsibility:** Decide what the user sees right now. The dashboard is not a static layout — it is dynamically composed by the agent every time the user opens the platform.

### 3.1 DashboardState

```cypher
(:DashboardState {
  user_id,
  priority_tasks,     -- JSON: [{task_id, title, reason, urgency}] — max 5
  featured_nodes,     -- JSON: [{node_id, name, why, life_area}] — max 3
  active_life_areas,  -- JSON: [{name, health, momentum, node_count}]
  plan_alerts,        -- JSON: [{plan_id, title, message, urgency, status}]
  today_focus,        -- str: agent-written sentence about what matters today
  quick_wins,         -- JSON: [{task_id, title, estimated_minutes}]
  stale_warning,      -- str or null: warning about abandoned area/plan
  pending_signals,    -- JSON: [{signal_id, message, type}] — signals ready now
  generated_at
})
```

### 3.2 Composition Algorithm

Triggered on: page load + every reflection cycle output + every plan health update.

```
1. Read UserModel → current_focus, blockers, momentum_topics
2. Read PlanHealth for all active plans → identify alerts + quick wins
3. Read hot KnowledgeNodes → filter by active life areas → select featured nodes
4. Read pending FocusSignals (deliver_at <= now) → include in pending_signals
5. Read today's tasks + overdue → score by urgency × relevance → select top 5
6. Write DashboardState → frontend queries this on load
```

**The today_focus sentence** is agent-written, specific, and honest:
- Good: *"Hoy prioriza el ejercicio 4 de cálculo. Tu parcial es en 3 días y llevas 2 días sin tocar ese tema."*
- Bad: *"¡Hola! ¿Listo para aprender hoy?"* — this is generic, worthless

### 3.3 What the UI does with DashboardState

The frontend doesn't decide importance. It reads `DashboardState` and renders:

```
Dashboard:
├── Today's Focus card  ← today_focus (agent sentence)
├── Priority Tasks      ← priority_tasks[0..2] (top 3 only, agent-ranked)
├── Quick Wins          ← quick_wins[0..1] (2 fast tasks to build momentum)
├── Plan Alerts         ← plan_alerts (any at_risk/derailing plans)
├── Featured Knowledge  ← featured_nodes (what's relevant to today's focus)
├── Life Areas          ← active_life_areas (with health indicator)
└── Notifications       ← pending_signals (FocusSignals ready for delivery)
```

### 3.4 Why This Matters

The user doesn't have to decide what to do. They open Latzu and the platform tells them — specifically, based on everything it knows. This is the difference between a task manager and a life intelligence system.

---

## Agent 4 — Notification Service (new)

**Responsibility:** Get the right message to the user wherever they are, learn from their responses, and calibrate future signals accordingly.

### 4.1 Architecture

```
Background worker (runs every 60 seconds):
│
├── QUERY: FocusSignal WHERE status='pending' AND deliver_at <= now
│
├── For each signal:
│   ├── Determine channel (see 4.2)
│   ├── Deliver
│   ├── SET status='sent', sent_at=now
│   └── Schedule auto-dismiss after 24h if no response
│
└── QUERY: FocusSignal WHERE status='sent' AND sent_at < 24h ago AND no response
    └── SET status='dismissed' (auto-dismiss)
```

### 4.2 Channel Selection

```python
def select_channel(signal: FocusSignal, user: User) -> str:
    if signal.type in ("reminder", "action") and user.phone_number:
        return "whatsapp"        # time-sensitive → reach them outside the app
    if signal.delivery_timing == "now":
        return "websocket"       # immediate in-app push
    return "notification_bell"  # queued in-app badge
```

WhatsApp credentials already exist in `.env.template`. The dispatcher calls the existing `/api/whatsapp` backend route.

### 4.3 Signal Effectiveness Learning

After every 7-day window, the Organizer Agent reads signal outcome data:

```cypher
MATCH (f:FocusSignal {user_id: $uid})
WHERE f.created_at >= $seven_days_ago
RETURN f.type AS type,
       sum(CASE WHEN f.status='acted' THEN 1 ELSE 0 END) AS acted,
       sum(CASE WHEN f.status='dismissed' THEN 1 ELSE 0 END) AS dismissed,
       count(*) AS total
```

This produces a `SignalEffectiveness` profile stored in `UserModel`:

```json
{
  "signal_effectiveness": {
    "nudge":       { "act_rate": 0.65, "frequency": "normal" },
    "reminder":    { "act_rate": 0.80, "frequency": "normal" },
    "insight":     { "act_rate": 0.20, "frequency": "reduce" },
    "celebration": { "act_rate": 0.90, "frequency": "normal" },
    "redirect":    { "act_rate": 0.30, "frequency": "reduce" }
  }
}
```

Rules:
- `act_rate > 0.5` → maintain frequency
- `act_rate < 0.3` for 2 consecutive weeks → halve frequency for that type
- `act_rate > 0.7` → slightly increase frequency + generate more of that type

Over time, the system learns what this specific user responds to and stops sending what they ignore.

### 4.4 Timing Intelligence

The agent tracks when signals get acted on vs. ignored across times of day. Over 2 weeks it builds a `PreferredContactWindow` in `UserModel`:

```json
{
  "preferred_contact_window": {
    "weekday_morning": 0.75,    // high act_rate
    "weekday_evening": 0.60,
    "weekend_morning": 0.80,
    "weekday_afternoon": 0.25,  // low act_rate — avoid
    "late_night": 0.10          // almost never acts — stop sending
  }
}
```

Future signals are scheduled to fall within high-act-rate windows.

---

## The Feedback Loop — How the System Compounds

This is what makes Latzu extraordinary: it gets smarter with every interaction.

```
Week 1:
  Agent knows: basic interaction patterns
  Output quality: generic — "you saved some notes, here's a tag suggestion"

Week 4:
  Agent knows: behavior patterns, real capacity, which signal types work
  Output quality: specific — "you always abandon plans in week 2, here's a structure that works for you"

Month 3:
  Agent knows: deep goal model, accurate capacity, signal effectiveness, knowledge frontier
  Output quality: advisor-level — "your pace on the thesis suggests you'll miss the July deadline by 3 weeks. Here's what to cut."
```

The compounding feedback loop:

```
USER ACTS
    ↓
InteractionEvent written (what happened, when, on what)
    ↓
Reflection cycle (what it means in context)
    ↓
UserModel updated (growing understanding, version++)
    ↓
┌───────────────────────────────────┐
│  Three parallel outputs:          │
│  1. AgentIntents (graph changes)  │
│  2. FocusSignals (messages)       │
│  3. PlanHealth (execution state)  │
│  4. DashboardState (what to show) │
└───────────────────────────────────┘
    ↓
User responds (acts, approves, dismisses, ignores)
    ↓
SignalEffectiveness updated
    ↓
Future outputs calibrated
    ↓
(repeat, smarter each time)
```

---

## Neo4j Schema Additions

```cypher
-- Planning Agent nodes --

(:PlanHealth {
  plan_id, user_id,
  score,                    -- 0-100
  status,                   -- on_track | at_risk | derailing | abandoned
  completion_rate,          -- float 0-1
  pace_vs_expected,         -- float (1.0 = on pace)
  days_since_activity,      -- int
  projected_completion,     -- ISO8601
  risk_factors,             -- JSON array of strings
  updated_at
})

(:TaskKnowledgeLink {
  task_id, node_id,
  relevance_score,          -- float 0-1
  created_by,               -- 'organizer' | 'user'
  created_at
})

-- Display Composer nodes --

(:DashboardState {
  user_id,
  priority_tasks,           -- JSON [{task_id, title, reason, urgency}]
  featured_nodes,           -- JSON [{node_id, name, why, life_area}]
  active_life_areas,        -- JSON [{name, health, momentum, node_count}]
  plan_alerts,              -- JSON [{plan_id, title, message, urgency}]
  today_focus,              -- str
  quick_wins,               -- JSON [{task_id, title, estimated_minutes}]
  stale_warning,            -- str or null
  pending_signals,          -- JSON [{signal_id, message, type}]
  generated_at
})

-- Notification Service nodes --

(:SignalDelivery {
  signal_id, user_id,
  channel,                  -- websocket | whatsapp | email | push
  delivered_at,
  response,                 -- acted | dismissed | null
  responded_at
})

-- UserModel additions (new fields on existing node) --
-- signal_effectiveness: JSON (type → {act_rate, frequency})
-- preferred_contact_window: JSON (time_slot → act_rate)
-- capacity_model: JSON {
--   avg_daily_minutes, avg_plan_completion_rate,
--   typical_abandonment_day, peak_productivity_window
-- }
```

---

## New Intent Types (Planning Agent)

| Intent | What it does | Risk |
|---|---|---|
| `adjust_plan_timeline` | Extend due date of a plan based on realistic capacity | medium |
| `reduce_plan_scope` | Remove or archive tasks from an overloaded plan | medium |
| `pause_plan` | Set plan status to paused when conflict detected | medium |
| `link_task_to_knowledge` | Connect task to relevant KnowledgeNodes | low |
| `create_recovery_plan` | Generate micro-plan to restart a derailing plan | low |
| `flag_floating_task` | Mark task with no goal connection | low |
| `suggest_quick_wins` | Surface easy completable tasks to build momentum | low |
| `goal_reality_check` | Propose revised timeline when plan is unrealistic | medium |

---

## New GraphQL Operations

```graphql
# Queries
planHealth(planId: String!): PlanHealth
allPlanHealth(userId: String!): [PlanHealth!]!
dashboardState(userId: String!): DashboardState
signalEffectiveness(userId: String!): SignalEffectiveness

# Mutations
recomputePlanHealth(planId: String!): PlanHealth
refreshDashboard(userId: String!): DashboardState
markSignalActed(signalId: String!): Boolean!
```

---

## Frontend Changes

### Self-organizing Dashboard

The dashboard page stops being a static grid of components. Instead:

```tsx
// On load
const { data } = useQuery(GET_DASHBOARD_STATE, { variables: { userId } });
const state = data?.dashboardState;

// Render is agent-driven
<TodayFocusCard message={state.today_focus} />
<PriorityTaskList tasks={state.priorityTasks} />       // agent-ranked, not all tasks
<QuickWins tasks={state.quickWins} />                   // 2 fast wins
<PlanAlerts alerts={state.planAlerts} />                // at_risk / derailing plans
<FeaturedKnowledge nodes={state.featuredNodes} />       // relevant to today
<LifeAreaGrid areas={state.activeLifeAreas} />          // health indicators
<NotificationBell signals={state.pendingSignals} />     // FocusSignals ready now
```

### Plans UI — Agent-aware Layout

The plans page adds health indicators to every plan card:

```tsx
<PlanCard plan={plan} health={planHealth[plan.id]}>
  <HealthBadge status={health.status} score={health.score} />
  <ProgressBar rate={health.completionRate} pace={health.paceVsExpected} />
  <ProjectedCompletion date={health.projectedCompletion} />
  {health.riskFactors.map(f => <RiskChip key={f} factor={f} />)}
</PlanCard>
```

If `status === "derailing"`, the card shows a recovery suggestion inline — directly from `AgentIntent`.

### IntentPanel — Mount It

```tsx
// In src/app/(dashboard)/layout.tsx
import { IntentPanel } from "@/components/IntentPanel";

export default function DashboardLayout({ children }) {
  return (
    <div>
      <Sidebar />
      <main>{children}</main>
      <IntentPanel />          {/* floating panel, already built */}
    </div>
  );
}
```

---

## Implementation Roadmap

### Phase 1 — Surface What's Already Built (1 week)
- [ ] Mount `IntentPanel` in dashboard layout
- [ ] Add `FocusSignal` notification bell to navbar
- [ ] Deploy backend to Cloud Run
- [ ] Wire 4 remaining events: `book.chapter.read`, `book.completed`, `workspace.visited`, `plan.milestone`

### Phase 2 — Planning Intelligence Agent (2–3 weeks)
- [ ] `PlanHealth` node + constraints + `recomputePlanHealth()` service
- [ ] `PlanHealth` updated after every `task.completed` / `task.updated`
- [ ] Realistic goal enforcement intent (fires on `plan.created`)
- [ ] `link_task_to_knowledge` intent executor
- [ ] New GraphQL queries: `planHealth`, `allPlanHealth`
- [ ] Plans UI: health badges, progress bars, projected completion
- [ ] Planning reflection cycle (separate from organizer, triggered by plan events)

### Phase 3 — Display Composer (1–2 weeks)
- [ ] `DashboardState` node + composer service
- [ ] Composer triggered on: page load + reflection output + plan health change
- [ ] Dynamic dashboard frontend (reads `DashboardState`)
- [ ] Agent-written `today_focus` sentence
- [ ] GraphQL query: `dashboardState`

### Phase 4 — Notification Service (1–2 weeks)
- [ ] Background worker (60s poller, separate from FastAPI request cycle)
- [ ] In-app delivery via WebSocket (existing Socket.IO)
- [ ] WhatsApp delivery via existing `/api/whatsapp` route
- [ ] `SignalDelivery` node for tracking responses
- [ ] `markSignalActed` mutation wired to notification UI
- [ ] Auto-dismiss after 24h

### Phase 5 — Compounding Intelligence (ongoing)
- [ ] `SignalEffectiveness` profiling (7-day rolling window)
- [ ] `PreferredContactWindow` learning (timing optimization)
- [ ] `capacity_model` in UserModel (actual work capacity from behavior)
- [ ] Cross-plan conflict detection
- [ ] Goal reality check model (calibrated from historical plan data)
- [ ] Plan recovery suggestions (auto-generated micro-plan for derailing plans)

---

## What Extraordinary Looks Like

By month 3, a university student using Latzu daily experiences this:

**Morning:**
They open the app. The dashboard says:
*"Hoy enfócate en el ejercicio 4 de cálculo diferencial. Tu parcial es en 3 días, llevas 2 días sin tocar ese tema, y históricamente rindes mejor en problemas de este tipo en las mañanas."*

Three specific tasks are shown — not a list of everything, just what matters. Two quick wins are suggested to warm up. The thesis plan has a yellow flag: 8 days without activity.

**Afternoon:**
A WhatsApp message arrives:
*"Terminaste 2 tareas hoy. El ejercicio 4 está listo. ¿Empezamos con el outline de la tesis este fin de semana? Solo necesitas 30 minutos el sábado."*

**Evening:**
The knowledge graph now has a new synthesis node: "Derivadas — reglas esenciales" — automatically created from the 4 fragmented notes they saved last week. They didn't ask for it. The agent knew they needed it.

**Sunday:**
A notification: *"Esta semana completaste 8/10 tareas. Tu ritmo en Cálculo es el mejor desde que empezaste. La tesis sigue atrasada — ¿la ponemos como prioridad de la próxima semana?"*

This is not a task manager. This is a system that understands your life, acts on your behalf, and tells you the truth about how you're doing.

---

## Design Principles

1. **The graph is the truth** — all agents read from and write to Neo4j. No agent has private state.
2. **Agents communicate through nodes, not calls** — clean separation, no coupling.
3. **Trust is earned, not assumed** — risky actions require approval. Low-risk actions happen automatically.
4. **Honesty over comfort** — the system tells users what's real, not what feels good. Abandoned plans are named. Unrealistic goals are flagged.
5. **Compounding intelligence** — the system gets smarter with every interaction. Week 1 is basic. Month 3 is extraordinary.
6. **User sovereignty** — the agent advises and acts on low-risk changes. The user always has final say. Nothing is forced.
7. **Silence is a signal too** — dismissed signals, ignored intents, unanswered messages all feed back into calibration. Ignoring is data.
