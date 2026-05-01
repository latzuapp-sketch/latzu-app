# Latzu Simplification Refactor — 2026-05-01

> Locks the scope of the simplification before any deletions. Each section
> below corresponds to a task ID in the session task list.

## Goal

Cut the codebase by ~40% by removing parallel concepts that do the same thing, without losing any user-facing capability the user actually relies on.

## Branch

`refactor/simplification` (both outer repo and `latzu-platform` submodule).

Baseline commit: `f97eec78` — locks in prior-session goal_engine work so the refactor starts from a clean delta.

## Irreducible core (kept untouched)

The five non-negotiables — Latzu without these isn't Latzu:

1. **Auth** — NextAuth + Google + JWT
2. **Knowledge graph** — KnowledgeNode + extraction (text/URL/YouTube/file) + embeddings + vector search + RAG
3. **One conversation surface** — chat with tool calls, streaming
4. **One reflective agent** — synthesizes UserContext, proposes actions
5. **One action layer** — plans/tasks/goals (unified), notes, SRS

Plus: curated 78-book library (already enriched, real asset), `trackInteraction` event logging, `recordStudyOutcome`.

## Cut list (delete outright)

| Target | Reason |
|---|---|
| `recordInteraction` legacy mutation | Superseded by `trackInteraction` |
| `apps/ai/services/learning/` (BKT) | Partial; not wired end-to-end |
| `MindMap.tsx` + related | Limited interactivity; not core |
| WhatsApp routes (untested) | Defer until needed |
| Stripe checkout UI (the partial half) | Backend stays; UI deferred |
| `agentNetworkStatus` GQL query | Debug-only |
| `curated-books.ts` static fallback | Neo4j is source of truth |
| `study_notifications.py` (separate channel) | Folds into unified inbox |
| `notification_poller.py` 60s polling | Replaced by event bus / WS direct push |

## Merge list (parallel concepts → one)

### M1. UserMemory + UserModel → UserContext

- Drop `apps/ai/services/memory.py` (UserMemory).
- Keep UserModel's richer schema; add a `summary` field for the chat-facing condensation.
- Single Neo4j label `:UserContext` (or rename UserModel in place).
- All readers/writers updated.

### M2. chat.py + study_agent.py + workspace_organizer.py → AgentRunner

- New `apps/ai/services/agent_runner.py` with one execution loop:
  ```python
  async def run(user_id, message, scope, tools, context, budget) -> AgentTurnResult
  ```
- `scope` ∈ {`chat`, `study`, `workspace`} just selects prompt addition + tool subset.
- `chat.py`, `study_agent.py`, `workspace_organizer.py` reduce to thin wrappers OR delete entirely; mutations call AgentRunner directly.

### M3. AgentIntent + FocusSignal → AgentAction

- One Neo4j label `:AgentAction` with fields: `id, user_id, type, title, description, payload, visibility, requires_response, response_options, status, was_effective, user_response, deliver_at, created_at`.
- `visibility` ∈ {`silent`, `ambient`, `inline`, `urgent`}.
- LLM picks visibility per action.
- Auto-applied actions: `visibility=silent` + status flips to `applied`.
- Bell/inbox surfaces query `:AgentAction WHERE visibility != 'silent' AND status = 'pending'`.

### M4. books_agent + planning_agent + plan_health → tools

- Drop `apps/ai/services/books_agent.py`, `planning_agent.py`, `agent_bus.py`, `plan_health.py` as parallel processes.
- Re-implement their core logic as tools the master agent calls when relevant:
  - `analyze_reading_patterns(user_id)`
  - `score_active_plans(user_id)`
- Drop `:AgentSummary` nodes.

### M5. Goal 6-step state machine → flexible asking

- Goal becomes `KnowledgeNode { type:'goal', lifecycle, gaps:[...] }` — drop the dedicated `:GoalNode` label.
- The agent reads `gaps` and asks the most informative missing field as a normal AgentAction (`visibility=inline`, `requires_response=true`).
- No `clarification_step`, no `pending_question_signal_id`.
- Plan generation triggers when `gaps` is empty.

### M6. lightweight/medium/deep reflection → reflect(budget)

- One `reflect(user_id, budget)` function.
- `budget` ∈ {`cheap`, `moderate`, `full`} controls context window + tools available.
- Trigger logic computes budget from event volume / significance.

### M7. 6 notification surfaces → one inbox

- Single `useInbox()` hook returning all unread AgentActions where visibility ≠ silent.
- Single `<InboxPanel />` component (replaces IntentPanel + AgentInsightCard + study_notifications + bell signal list + plan-health badges).
- The bell becomes the trigger for `<InboxPanel />`.
- Per-page chips (e.g., "this plan is at-risk") read from the same query, scoped by `payload.targetId`.

## Frontend collapse

| Merged | Into |
|---|---|
| `useLibrary` + `useKnowledge` | `useGraph` |
| `usePlans` + `useGoals` + `usePlanning` + `usePlanHealth` | `usePlans` |
| `useOrganizerAgent` + `useAgentNetwork` (+ goal/inbox hooks) | `useAgent` |
| `/knowledge` page | merged into `/library` |
| `/personalizando` page | folded into `/onboarding` |

## Execution order

1. **#6 ✅** — Baseline commit (done)
2. **#7** — This plan (in progress)
3. **#8** — Cut list (one commit per logical group)
4. **#9** — M1: UserContext merge
5. **#11** — M3: AgentAction merge (before M4/M5/M7 which depend on it)
6. **#12** — M4: sub-agents become tools
7. **#13** — M5: goal state machine collapse
8. **#14** — M6: reflect(budget)
9. **#10** — M2: AgentRunner (last because it depends on the simplified context + actions)
10. **#15** — M7: unified inbox (frontend)
11. **#16** — Frontend hook/page collapse
12. **#17** — Verification pass
13. **#18** — Update LATZU_PROJECT_CONTEXT.md

## Verification per step

- Backend: `python -c "from apps.main import app"` smoke imports
- Frontend: `cd latzu-platform && npx tsc --noEmit`
- Final pass: full type-check + boot the dev server + spot-check critical pages

## Out of scope (deferred)

- **Tier 1 (Presence)**: always-on chat dock in layout shell, page-context envelope, streaming reflection visibility
- **Tier 2 (Loops)**: immediate streaming on signal response, interruptible WS, in-context proposal cards
- **Tier 3 (Cross-modal)**: voice I/O, WhatsApp delivery, conversation primitive across modalities, activity log

These are net-new features that should be built ON TOP of the simplified base. Will propose separately after this refactor lands.

## Risk

- ~80 files touched; some breaking semantic changes.
- All work on `refactor/simplification` branch; `main` untouched.
- Each tier is its own commit so any tier can be reverted independently.
- No deployment until the full refactor + verification passes.
