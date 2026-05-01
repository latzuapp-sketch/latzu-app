# Adaptive Study Plan Agent — Deep Technical Reference

This document explains how the adaptive study plan agent works end to end: from the user clicking "Asesor IA" in the browser, all the way through Gemini's tool-calling loop, Neo4j persistence, background notification generation, and back to the React UI.

---

## Table of Contents

1. [System Overview](#1-system-overview)
2. [Multi-Model Routing](#2-multi-model-routing)
3. [The Agent Turn Loop](#3-the-agent-turn-loop)
4. [Study Agent Tool Subset](#4-study-agent-tool-subset)
5. [Session & History Management](#5-session--history-management)
6. [Study Outcomes — Recording Performance](#6-study-outcomes--recording-performance)
7. [Plan Adaptation](#7-plan-adaptation)
8. [Predictions Engine](#8-predictions-engine)
9. [Proactive Notifications](#9-proactive-notifications)
10. [Background Tasks](#10-background-tasks)
11. [GraphQL API Layer](#11-graphql-api-layer)
12. [Frontend Components](#12-frontend-components)
13. [Neo4j Data Model](#13-neo4j-data-model)
14. [Data Flow — End to End](#14-data-flow--end-to-end)

---

## 1. System Overview

The adaptive study agent is a **specialized sub-agent** of the Latzu AI platform. It shares the same Gemini client and tool-call infrastructure as the main chat agent, but is isolated along three axes:

| Axis | Main Agent | Study Agent |
|---|---|---|
| System prompt | General assistant | Study-focused, Spanish, empathetic |
| Tool set | All 15+ tools | 12 focused study tools |
| Session history | `ChatSession` / `Message` nodes | `StudyAgentSession` / `StudyMessage` nodes |
| Entry point | `send_message()` in `chat.py` | `send_study_message()` in `study_agent.py` |

Both agents share:
- `agent_chat_turn()` in `gemini.py` — the core agentic loop
- `ToolExecutor` in `agent_tools.py` — the tool dispatcher
- `UserMemory` — the AI-generated learning profile

The separation is intentional: a conversation about Python fundamentals should not contaminate a conversation about project management, and vice versa.

---

## 2. Multi-Model Routing

Latzu uses three distinct Gemini model slots configured in `core/config.py`:

```python
ai_model_name: str        # Used by embeddings, single-shot generation
agent_model_name: str     # Used by both agents for interactive chat
content_model_name: str   # Used for quiz/lesson/flashcard generation
```

In `.env`:
```
AGENT_MODEL_NAME=gemini-2.5-flash-lite
CONTENT_MODEL_NAME=gemini-3.1-flash-lite-preview
```

**Why separate models?**  
Interactive chat needs low latency — the user is waiting. Content generation (quizzes, lessons) can tolerate slightly higher latency in exchange for higher quality output. The `content_model_name` slot lets you use a more capable model without affecting the chat experience.

**How routing works:**  
The GraphQL `SendMessageInput` accepts a `content_generation: bool` flag. When `True`, `chat.py` reads `settings.content_model_name` instead of `settings.agent_model_name`:

```python
# apps/ai/services/chat.py
_model = settings.content_model_name if content_generation else settings.agent_model_name
reply, actions = await agent_chat_turn(..., model_name=_model, ...)
```

The flag flows: `TaskViews.tsx` (frontend) → `SEND_MESSAGE` mutation → `SendMessageInput` → `send_message()` → `agent_chat_turn()` → Gemini API.

The study agent always uses `agent_model_name` directly because it is interactive.

---

## 3. The Agent Turn Loop

The core of both agents is `agent_chat_turn()` in `apps/ai/services/gemini.py`. It implements a **tool-calling loop**:

```
User message
    │
    ▼
Gemini generates response
    │
    ├─ If text only → return (reply, actions)
    │
    └─ If function_call parts:
           │
           ▼
       Execute each tool via ToolExecutor
           │
           ▼
       Send tool results back to Gemini
           │
           ▼
       Gemini generates new response
           │
       (repeat up to max_tool_calls times)
```

**Key implementation details in `gemini.py`:**

```python
async def agent_chat_turn(
    history, user_message, tool_executor,
    tools_override=None,      # ← study agent passes its focused subset here
    max_tool_calls=10,
    ...
) -> tuple[str, list[AgentAction]]:

    tools = tools_override if tools_override is not None else get_agent_tools()

    chat = client.aio.chats.create(
        model=model_name,
        config=GenerateContentConfig(
            tools=tools,
            tool_config=ToolConfig(
                function_calling_config=FunctionCallingConfig(mode=AUTO)
            ),
            automatic_function_calling=AutomaticFunctionCallingConfig(disable=True),
        ),
        history=gemini_history,
    )
```

`automatic_function_calling` is disabled deliberately — Latzu executes tools itself so it can:
1. Emit real-time events (tool_start / tool_complete) during streaming
2. Inject `user_id` into every tool call (Gemini can't do this)
3. Record `AgentAction` objects for the frontend to display

The loop handles the multi-turn protocol:

```python
for _ in range(max_tool_calls):
    response = await chat.send_message(message)
    
    if all parts are text:
        return "".join(text parts), actions
    
    tool_results = []
    for fn_call in function_call_parts:
        result = await tool_executor.execute(fn_call.name, fn_call.args)
        actions.append(AgentAction(toolName=fn_call.name, args=..., result=..., status="ok"))
        tool_results.append(Part.from_function_response(name=fn_call.name, response=result))
    
    message = tool_results  # feed results back for next iteration
```

Gemini will chain tool calls naturally: e.g., `get_plan_details` → parse result → `adapt_plan_tasks` → summarize changes.

---

## 4. Study Agent Tool Subset

The study agent gets a focused set of 12 tools instead of the full 15+. This matters because:
- Fewer tools = smaller prompt = less hallucination about which tool to use
- Gemini is less likely to call irrelevant tools (e.g., `create_workspace`) mid-conversation

The subset is defined in `agent_tools.py`:

```python
_STUDY_AGENT_TOOL_NAMES = {
    # Core study planning
    "create_study_plan",
    "create_task",
    "create_multiple_tasks",
    "update_task",
    "list_tasks",

    # Progress & data
    "get_learning_progress",
    "get_due_flashcards",

    # Study-specific (new)
    "record_study_outcome",
    "get_plan_details",
    "adapt_plan_tasks",
    "get_study_predictions",
    "generate_proactive_insight",
}

def get_study_agent_tools() -> list:
    return [types.Tool(function_declarations=[
        types.FunctionDeclaration(name=s["name"], ...)
        for s in _TOOL_SCHEMAS if s["name"] in _STUDY_AGENT_TOOL_NAMES
    ])]
```

### The 5 New Study-Specific Tools

#### `record_study_outcome`
Records a completed study activity. Input: `task_id`, `outcome_type` (quiz/flashcard/reading/practice), and type-specific fields (`score_correct`, `score_total`, `cards_reviewed`, `duration_minutes`).

The executor computes derived metrics:
```python
if otype == "quiz":
    data["score_pct"] = round((correct / total) * 100)
```
Then calls `study_outcomes.record_outcome()` which writes a `(:StudyOutcome)` node to Neo4j.

#### `get_plan_details`
Fetches a plan's full state: plan metadata, all tasks with status/dates, and a performance summary. The performance summary is computed by `get_plan_performance_summary()` which aggregates:
- Task completion rate
- Average quiz score across all `(:StudyOutcome {outcome_type: "quiz"})` nodes linked to plan tasks
- Number of flashcard sessions
- Total cards reviewed

The agent uses this to answer "How am I doing with my plan?"

#### `adapt_plan_tasks`
Applies concrete adaptations to an existing plan. Accepts an array of action objects:

| Action | What it does | Neo4j op |
|---|---|---|
| `reschedule` | Change `dueDate` on a task | `SET t.properties = ...` |
| `reprioritize` | Change `priority` field | `SET t.properties = ...` |
| `skip` | Mark task as done with `skipped: true` | `SET t.properties = ...` |
| `add_review` | Insert a new review task into the plan | `CREATE (:PlanningTask)` |

The agent is instructed to use this when it detects quiz scores below 60% or overdue tasks.

#### `get_study_predictions`
Computes forward-looking metrics without ML — pure heuristics on real data:

```
completion_rate = done_tasks / total_tasks * 100
overdue_tasks   = tasks WHERE dueDate < today AND status != "done"
upcoming_tasks  = tasks WHERE dueDate in [today, today+7] AND status = "todo"
                  sorted by dueDate ASC
```

The result tells the agent what the student should study today and whether the plan is at risk.

#### `generate_proactive_insight`
Saves a notification immediately (not as a background task). The agent calls this during a conversation when it detects something notable — a completed phase, a perfect quiz, a dangerous delay. Unlike the background notification system, this is synchronous and intentional.

---

## 5. Session & History Management

The study agent uses its own Neo4j nodes, completely separate from the main chat history.

**Graph schema:**
```
(:StudyAgentSession {
    session_id: uuid,
    user_id:    string,
    created_at: ISO8601,
    updated_at: ISO8601
})
-[:HAS_MESSAGE]->
(:StudyMessage {
    id:        uuid,
    role:      "user" | "assistant",
    content:   string,
    timestamp: ISO8601
})
```

**Session resolution in `send_study_message()`:**

```python
session_id = await get_or_create_study_session(session_id, user_id)
```

- If `session_id` is provided and exists in Neo4j → reuse it
- Otherwise → create a new `StudyAgentSession` node

**History loading:**

```cypher
MATCH (s:StudyAgentSession {session_id: $sid})-[:HAS_MESSAGE]->(m:StudyMessage)
WITH m ORDER BY m.timestamp DESC LIMIT 30
RETURN m.role, m.content
ORDER BY m.timestamp ASC
```

Note the double ordering: DESC first to get the last 30 messages, then ASC to feed them to Gemini in chronological order. This creates a sliding window of context — older messages are automatically dropped.

**Saving messages:**  
User and assistant messages are persisted to Neo4j *before* and *after* the LLM call respectively, ensuring history survives crashes mid-generation.

---

## 6. Study Outcomes — Recording Performance

Study outcomes are written from two places:

### A. From the Frontend (immediate, explicit)

When a student finishes a quiz or flashcard session in `TaskViews.tsx`, the frontend fires `RECORD_STUDY_OUTCOME` directly:

```typescript
// QuizView — after clicking "Ver resultado"
await recordOutcome({
    variables: {
        input: {
            taskId: task.id,
            outcomeType: "quiz",
            scoreCorrect: score,
            scoreTotal: questions.length,
        }
    }
});

// FlashcardMainView — after completing a session
await recordOutcome({
    variables: {
        input: {
            taskId: task.id,
            outcomeType: "flashcard",
            cardsReviewed: cards.length,
        }
    }
});
```

This hits the `recordStudyOutcome` GraphQL mutation → `mutations.py` → `study_outcomes.record_outcome()`.

### B. From the Study Agent (conversational)

If a user tells the agent "I scored 7/10 on the Python quiz", the agent calls `record_study_outcome` via tool call with the same data.

### Neo4j structure:
```
(:EntityInstance:PlanningTask {id: task_id})
    -[:HAS_OUTCOME]->
(:StudyOutcome {
    id:           uuid,
    user_id:      string,
    task_id:      string,
    outcome_type: "quiz" | "flashcard" | "reading" | "practice",
    data:         JSON string,   ← score_pct, cards_reviewed, duration_minutes, etc.
    completed_at: ISO8601
})
```

The `MERGE` on the `:HAS_OUTCOME` relationship is done in a second query after node creation, because the task node may not exist (e.g. if the user deletes it). The outcome is always created; the relationship is optional.

---

## 7. Plan Adaptation

Plan adaptation is a **Gemini-driven decision**, not a rule engine. Here is the typical call sequence when a student asks "Adapta mi plan según mi progreso":

```
User: "Adapta mi plan según mi progreso"
    │
    ▼
Gemini (guided by system prompt):
    Call get_learning_progress({})
    → { tasks: { completed: 3, pending: 8 }, flashcards: { due: 12 } }

    Call get_plan_details({ plan_id: "abc" })
    → { tasks: [...], performance: { completion_pct: 27, avg_quiz_score: 52 } }

    Call get_study_predictions({})
    → { overdue_tasks: [...], upcoming_tasks: [...], completion_rate: 27 }

    Gemini analyzes: quiz avg 52% < 60% threshold + 3 overdue tasks
    
    Call adapt_plan_tasks({
        plan_id: "abc",
        reason: "Promedio de quiz bajo (52%) y 3 tareas atrasadas",
        actions: [
            { action: "add_review", review_title: "Repaso: Álgebra", review_due_date: "2026-04-28", review_content_type: "quiz" },
            { action: "reschedule", task_id: "t1", new_due_date: "2026-04-30" },
            { action: "reschedule", task_id: "t2", new_due_date: "2026-05-02" },
        ]
    })

    Gemini generates text reply:
    "Detecté que tu promedio en quizzes es 52% y tienes 3 tareas atrasadas.
     Aquí están los cambios que hice: ..."
```

The adaptation is **reversible** only through the UI (editing tasks manually). There is no undo mechanism in the API — the agent explains what it changed and why.

---

## 8. Predictions Engine

`_get_study_predictions()` in `agent_tools.py` returns a structured prediction without any ML:

```python
completion_rate = (done / total) * 100

overdue_tasks = [
    task for task in all_tasks
    if task.dueDate < today and task.status != "done"
]

upcoming_tasks = [
    task for task in all_tasks
    if today <= task.dueDate <= today + 7 days
    and task.status == "todo"
    sorted by dueDate ASC
]

# Estimated completion date
remaining = total - done
daily_rate = done_this_week / 7  # tasks per day
if daily_rate > 0:
    days_left = remaining / daily_rate
    estimated_completion = today + days_left
```

The result is passed to Gemini which interprets it in natural language. Gemini adds the qualitative judgment (e.g., "estás en riesgo de no terminar si no estudias mañana") — the code only provides the numbers.

---

## 9. Proactive Notifications

Proactive notifications are generated **outside of user conversations**, in background asyncio tasks. They are stored as `(:StudyNotification)` nodes and fetched by the frontend notification bell.

### Notification types

| Type | Icon | Color | When used |
|---|---|---|---|
| `insight` | Lightbulb | amber | General learning observation |
| `reminder` | BellRing | blue | Upcoming task / flashcards due |
| `achievement` | Trophy | emerald | Completed phase, streak, perfect quiz |
| `prediction` | TrendingUp | purple | Estimated completion, pace projection |
| `adapt` | Settings2 | rose | Plan was automatically adjusted |

### Generation pipeline

After every study agent message, the system checks: "Should we generate notifications now?"

```python
async def should_generate_notifications(user_id) -> bool:
    cutoff = now - 12 hours
    recent = COUNT(StudyNotification WHERE created_at > cutoff)
    return recent == 0
```

If the check passes, `generate_proactive_notifications()` is called with the student's full state:

```python
async def generate_proactive_notifications(
    user_id, progress, performance, upcoming_tasks, user_memory
) -> list[dict]:
```

This function builds a detailed prompt containing:
- Learning profile summary from `UserMemory`
- Task completion stats (total, today, this week)
- Active plans count
- Flashcards due
- Recent quiz scores and flashcard sessions
- Next 5 upcoming tasks

Then calls `generate_json()` which hits Gemini and parses the JSON array response:

```json
[
  { "message": "Llevas 3 días sin estudiar. ¿Retomamos hoy?", "type": "reminder" },
  { "message": "Tu promedio en quizzes bajó al 52%. Repasa antes de continuar.", "type": "adapt" }
]
```

Each notification is truncated to 130 characters and saved as a `(:StudyNotification)` node.

---

## 10. Background Tasks

The study agent uses `asyncio.create_task()` for non-blocking work after each turn:

```python
# in send_study_message()

# Fire and forget — does not block the response
if user_id:
    asyncio.create_task(_maybe_generate_notifications(user_id, user_profile))
    asyncio.create_task(_safe_update_memory(user_id, all_msgs, user_profile))
```

**Why `create_task` and not `await`?**  
Both operations are expensive (multiple Neo4j queries + an LLM call). Making the user wait for them would add 1-3 seconds to every message. With `create_task`, the HTTP response returns immediately and these run concurrently in the same event loop.

**Failure isolation:**  
Both tasks wrap their work in `try/except` and log warnings. A failure in notification generation never surfaces to the user:

```python
async def _safe_update_memory(user_id, msgs, profile):
    try:
        await update_user_memory_from_session(user_id, msgs, profile)
    except Exception as exc:
        logger.warning("Background memory update failed: %s", exc)
```

**Memory update pipeline** (`_safe_update_memory`):  
After every few messages, the agent's conversation is passed to `update_user_memory_from_session()` which asks Gemini to extract:
- Topics the user is learning
- Knowledge gaps identified
- Learning style inferences (prefers quizzes vs. reading, etc.)
- A natural-language summary

This is stored in `(:UserMemory)` and injected into the system prompt on the next session via `get_user_context_string()`.

---

## 11. GraphQL API Layer

### Mutations

**`studyAgentMessage`**

```graphql
mutation StudyAgentMessage($input: StudyAgentInput!) {
  studyAgentMessage(input: $input) {
    sessionId
    reply
    actions { toolName args result status }
  }
}
```

Input: `{ message, sessionId?, userProfile? }`  
Maps to: `study_agent.send_study_message()`  
Returns: session continuation token, AI reply text, list of tool calls made

**`recordStudyOutcome`**

```graphql
mutation RecordStudyOutcome($input: StudyOutcomeInput!) {
  recordStudyOutcome(input: $input) {
    outcomeId
    recorded
  }
}
```

Input: `{ taskId, outcomeType, scoreCorrect?, scoreTotal?, cardsReviewed?, durationMinutes? }`  
Maps to: `study_outcomes.record_outcome()`

**`markNotificationsRead`**

```graphql
mutation MarkNotificationsRead {
  markNotificationsRead { success message }
}
```

Maps to: `study_notifications.mark_all_read(user_id)`  
Called automatically when the user opens the notification dropdown.

### Queries

**`studyNotifications`**

```graphql
query GetStudyNotifications($unreadOnly: Boolean, $limit: Int) {
  studyNotifications(unreadOnly: $unreadOnly, limit: $limit) {
    id message type action read createdAt
  }
}
```

Maps to: `study_notifications.get_notifications()`  
The frontend calls this with `fetchPolicy: "cache-and-network"` so it shows cached results instantly and refreshes in the background.

### Authentication context

All study-related mutations/queries extract `user_id` from the Strawberry `Info` context, which is populated by the JWT middleware on every request. If no valid JWT is present, the resolver returns an appropriate error.

---

## 12. Frontend Components

### `StudyAgentChat.tsx` — The floating chat panel

A self-contained chat UI fixed to `bottom: 4, right: 4`. Key design decisions:

**State:**
- `messages: Message[]` — local array, starts with the welcome message
- `sessionId: string | null` — returned by the first mutation response; passed in subsequent calls to maintain conversation continuity
- `expanded: boolean` — toggles between `400×580px` and `inset-4` (full screen)

**Quick starters:**  
Shown only when `messages.length === 1` (the welcome message). Clicking one calls `send(text)` directly, bypassing the textarea.

**Auto-resize textarea:**  
The textarea height is recalculated on every `input` event:
```typescript
el.style.height = "auto";
el.style.height = `${Math.min(el.scrollHeight, 128)}px`;
```
This lets it grow with content up to 128px (≈6 lines) and then scroll.

**Markdown rendering:**  
Agent replies use `ReactMarkdown` with `remarkGfm` for tables, task lists, and bold text. User messages use `whitespace-pre-wrap` for multiline support.

**Session continuity:**  
```typescript
const { data } = await studyAgentMessage({ variables: { input: {
    message: trimmed,
    sessionId: sessionId ?? undefined,  // undefined = start new session
    userProfile: userId ? { userId } : undefined,
}}});
if (result?.sessionId) setSessionId(result.sessionId);
```

The first call has no `sessionId` → backend creates one → returns it → subsequent calls reuse it. The session persists for the lifetime of the component (until `onClose` is called).

### `StudyNotifications.tsx` — The bell badge

A controlled popover anchored to a bell button in the study page header.

**Unread count badge:**  
Computed from the query result: `notifications.filter(n => !n.read).length`. Shows "9+" if > 9.

**Mark-as-read on open:**  
```typescript
const handleOpen = () => {
    setOpen(true);
    if (unreadCount > 0) markRead();  // fires mutation, then refetches
};
```

The `markRead` mutation is an optimistic "mark all" — there is no per-notification read tracking. Opening the dropdown = reading everything.

**Backdrop click to close:**  
A transparent `fixed inset-0 z-40` div catches clicks outside the dropdown and calls `setOpen(false)`.

**Type-to-icon mapping:**
```typescript
const TYPE_META = {
    insight:     { icon: Lightbulb,  color: "text-amber-400"   },
    reminder:    { icon: BellRing,   color: "text-blue-400"    },
    achievement: { icon: Trophy,     color: "text-emerald-400" },
    prediction:  { icon: TrendingUp, color: "text-purple-400"  },
    adapt:       { icon: Settings2,  color: "text-rose-400"    },
};
```

Unknown types fall back to `insight`.

---

## 13. Neo4j Data Model

```
(:StudyAgentSession)
    -[:HAS_MESSAGE]->  (:StudyMessage)

(:EntityInstance:ActionPlan)        ← study plan
    ← referenced by planId field →
(:EntityInstance:PlanningTask)      ← individual study tasks
    -[:HAS_OUTCOME]->  (:StudyOutcome)

(:StudyNotification)                ← proactive notifications (standalone, user_id field)

(:UserMemory)                       ← shared with main agent (interests, gaps, style)
```

**Why `properties` as a JSON string instead of direct Neo4j properties?**  
`EntityInstance` nodes store all domain fields in a single `properties: string` (JSON-encoded). This was a pre-existing architectural decision — it lets new fields be added to tasks/plans without Neo4j schema migrations. The tradeoff is that you cannot use Neo4j property indexes on plan/task fields; filtering requires loading nodes and parsing in Python.

`StudyOutcome` and `StudyNotification` nodes use direct Neo4j properties (not JSON blobs) because they are purpose-built nodes with a fixed schema, enabling property-level indexing and simpler Cypher.

---

## 14. Data Flow — End to End

Here is the complete flow for "Adapta mi plan según mi progreso":

```
Browser
  │
  │  POST /graphql (aiClient, port 8001)
  │  mutation: studyAgentMessage { message: "Adapta mi plan..." }
  ▼
apps/ai/graphql/mutations.py
  study_agent_message()
  → extracts user_id from JWT context
  → calls study_agent.send_study_message(message, session_id, user_id, user_profile)
  │
  ▼
apps/ai/services/study_agent.py — send_study_message()
  1. get_or_create_study_session()     → Neo4j: MATCH or CREATE StudyAgentSession
  2. get_user_context_string(user_id)  → Neo4j: MATCH UserMemory
  3. get_study_session_history()       → Neo4j: last 30 StudyMessages
  4. _save_study_message("user", ...)  → Neo4j: CREATE StudyMessage (parallel with #3)
  5. agent_chat_turn(tools_override=get_study_agent_tools())
  │
  ▼
apps/ai/services/gemini.py — agent_chat_turn()
  Iteration 1:
    Gemini sees history + "Adapta mi plan..."
    → Returns FunctionCall: get_learning_progress({})
    ToolExecutor._get_learning_progress() → Neo4j: count tasks, flashcards, plans
    → Returns FunctionCall: get_plan_details({ plan_id: "abc" })
    ToolExecutor._get_plan_details() → Neo4j: fetch plan + tasks + outcomes
    → Returns FunctionCall: adapt_plan_tasks({ ... })
    ToolExecutor._adapt_plan_tasks() → Neo4j: SET/CREATE PlanningTask nodes
  Iteration 2:
    Gemini receives all tool results
    → Returns text: "Detecté que..."
  Return (reply_text, [AgentAction, AgentAction, AgentAction])
  │
  ▼
study_agent.send_study_message() continues
  6. _save_study_message("assistant", reply) → Neo4j: CREATE StudyMessage
  7. asyncio.create_task(_maybe_generate_notifications(...))  [non-blocking]
  8. asyncio.create_task(_safe_update_memory(...))           [non-blocking]
  9. return SendMessageResponse(session_id, reply, actions)
  │
  ▼
GraphQL serializes → JSON response → Apollo Client cache update
  │
  ▼
StudyAgentChat.tsx
  setMessages([...prev, { role: "assistant", content: reply }])
  setSessionId(result.sessionId)  ← stored for next turn
  │
  ▼
User sees Gemini's reply rendered as Markdown
  with 3 tool-call badges visible in the UI
```

**Concurrently (background):**

```
_maybe_generate_notifications()
  should_generate_notifications() → Neo4j: any notification in last 12h?
  → No: _get_learning_progress(), _get_study_predictions()
  → get_user_memory()
  → generate_proactive_notifications() → Gemini API → 2-4 notification dicts
  → create_notification() × N → Neo4j: CREATE StudyNotification × N

_safe_update_memory()
  update_user_memory_from_session() → Gemini API → updated interests/gaps/style
  → Neo4j: MERGE UserMemory SET summary, interests, ...
```

**Next time the user opens the study page:**

```
StudyNotifications.tsx
  GET_STUDY_NOTIFICATIONS query (fetchPolicy: cache-and-network)
  → returns 2-4 new notifications
  → bell badge shows unread count
  → user clicks bell → markNotificationsRead mutation → all marked read
```
