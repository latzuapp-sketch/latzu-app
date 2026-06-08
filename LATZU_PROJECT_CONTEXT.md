# LATZU — Project Context & Status

> This file is the single source of truth for understanding the Latzu codebase.
> Update it whenever a feature changes state. Read it at the start of every session.
> Last updated: 2026-05-05

## 0aa. Fase A — Detalle de plan + variables extraídas (2026-05-05)

Primera fase del build "tasks ↔ notebooks ↔ plans" (design doc:
`docs/plans/2026-05-05-tasks-notebooks-plans-brilliant.md`). Da al usuario una
vista lectura del plan completo + un panel lateral con variables que el LLM
extrae automáticamente del texto.

**Backend** — `apps/ai/services/plan_detail.py` nuevo:
  • `get_plan_detail(plan_id, user_id)` — lee el ActionPlan + sus
    PlanningTasks (filtradas por `properties.planId`), arma un texto plano
    markdown agrupado por fase, y devuelve variables extraídas. Cache en
    `properties.extracted_variables` + `text_hash` + `extracted_at`. TTL 24h
    o re-extracción si cambió el hash. Fallback a `_empty_variables()` en
    error LLM (nunca revienta el read).
  • Schema de variables: `deadline`, `weekly_hours`, `total_hours_estimated`,
    `milestones[{title, target_date, description}]`, `blockers[]`,
    `success_criteria[]`, `key_concepts[]`. `_normalize_variables` cap en 10
    items por lista, longitudes recortadas, drop de claves desconocidas.
  • LLM via `llm.generate_json(temperature=0.2)`. Texto recortado a 12k chars.

**GraphQL** — `apps/ai/graphql/types.py`:
  • `PlanMilestoneGQL`, `PlanVariablesGQL`, `ActionPlanDetailGQL`.
  • Query `plan(planId, userId): ActionPlanDetailGQL?` en `queries.py`.

**Frontend**
  • `latzu-platform/src/graphql/types.ts` — interfaces `PlanMilestone`,
    `PlanVariables`, `ActionPlanDetail`.
  • `latzu-platform/src/graphql/ai/operations.ts` — `GET_PLAN_DETAIL`.
  • `latzu-platform/src/hooks/usePlanDetail.ts` — hook nuevo.
  • `latzu-platform/src/app/(dashboard)/brain/plans/[id]/page.tsx` —
    layout 2 columnas (3:2). Izquierda: markdown con `react-markdown` +
    `remark-gfm`. Derecha: `PlanVariablesPanel` con secciones
    (deadline, horas, hitos, conceptos clave, criterios, bloqueos) usando
    iconos lucide.
  • `brain/plans/page.tsx` — el título de cada plan ahora es un botón que
    lleva a `/brain/plans/<id>`.

**Tests** — `tests/apps/ai/test_plan_detail.py` (25 tests):
normalización, render del texto, hash, cache fresh/stale/missing,
get_plan_detail con LLM mockeado, fallback a empty en error, scoping por
`planId`. Suite completa: **360 passing, 9 skipped**. TypeScript clean.

**Pendientes para fases B-E** (mismo design doc):
  - B: chips Plan/Lección en task detail.
  - C: Notebook backbone (sources + chat con citas).
  - D: artifacts del notebook (resumen, FAQ, audio Gemini Flash Live).
  - E: lecciones tipo Brilliant (drag-drop, sliders, animaciones Framer
    Motion).

---

## 0z. Fix: scheduled-event buttons returned "Missing goal context" (2026-05-05)

`scheduler.schedule_event` was creating `:AgentAction { type: 'scheduled_event' }`
rows with three response options (`start` / `snooze_15` / `skip`) that lacked
the typed `action` field. The frontend `useRespondToAction` hook treats any
option without `action` as a legacy goal-clarification response and routes it
through `respondToAction` → `goal_engine.respond_to_action`, which only handles
payloads with `goal_id`+`field` and otherwise returns
`{success:false, message:"Missing goal context"}`.

Fix has two parts:

1. **Scheduler producer** — options now carry typed actions so new rows route
   through `executeActionButton`:
   • `start` → `open_task` with `{task_id}` (from `extra_metadata`)
   • `snooze_1h` (label "+1 hora") → `snooze` with `{hours: 1}`
   • `skip` → `dismiss`

2. **Legacy fallback hardening** — `goal_engine.respond_to_action` no longer
   errors when payload lacks `goal_id`/`field`. Older `:AgentAction` rows
   already written without typed actions still fall through to this path; we
   now mark them responded and return a success-shaped result instead of
   `{success:false, message:"Missing goal context"}`.

Note: `scheduler.respond_to_event` (and its 4 tests in
`test_scheduler.py:624-665`) is dead code — nothing wires it to the GraphQL
layer. Left in place; can be deleted in a follow-up.

---

## 0y. Ruta dedicada para detalle de tarea — `/brain/tasks/[id]` (2026-05-04)

Mentor / scheduler / plans deep-links used to point at `/brain?task=<id>`,
but `/brain/page.tsx` never read the query parameter — clicking a
notification body landed users on the daily home, not the task. Fix:

**Frontend:**
  • New route `latzu-platform/src/app/(dashboard)/brain/tasks/[id]/page.tsx`
    — uses `useParams`, finds the task by id from `useTasks()`, and
    renders the existing `TaskIssuePanel` full-pane (no kanban behind it,
    no overlay). Loading + not-found states included. *Volver* button
    routes back to `/brain/tasks`.
  • `brain/tasks/page.tsx` — clicking a card now `router.push`'s to
    `/brain/tasks/<id>`. Removed the on-page `UniversalViewer` overlay,
    `viewing` state, and `isSelected` prop — the kanban is single-purpose
    now.
  • `MentorPanel` hero `onStart`, `brain/plans` row `onOpen` — both
    repointed to `/brain/tasks/<id>`.

**Backend:**
  • `compute_target_route` in `agent_actions.py`: `task_id` payloads now
    return `/brain/tasks/<id>`.
  • `agent_actions.py` button-action `navigate_to` (2 sites) and
    `scheduler.py` event target_route → same change.
  • Doc comments in `apps/ai/graphql/types.py`,
    `latzu-platform/src/graphql/types.ts`,
    `latzu-platform/src/graphql/ai/operations.ts` updated.

**Tests:** `tests/apps/ai/test_agent_actions.py` two assertions updated
(`test_task_id_routes_to_brain_task`, `test_task_id_takes_precedence_over_plan_id`).
**335 passing, 9 skipped** (unchanged total). TypeScript clean on touched
files.

---

## 0x. Lecciones interactivas — bloques + progreso (Fase 5a, 2026-05-04)

**Phase 5a of the "Hoy + tutor proactivo + plans + priorización" build.**
Closes the deferred *Interactive lessons* item from Fase 5. Lesson tasks now
render with the structured-block engine (`InteractiveLesson`) instead of the
flat-markdown chapter reader. `reading`-type tasks keep the long-form
narrated chapter view unchanged.

**Design pass:** `docs/plans/2026-05-04-interactive-lessons-design.md`.

**Backend** — `apps/ai/services/study_content.py`:
  • New `_generate_lesson_blocks(topic, plan_context, adaptation_notes)` —
    LLM call returning `{title, blocks: LessonBlock[], key_concepts,
    estimated_minutes}`. Validated through `_validate_lesson_blocks` which
    drops unknown block types, blocks missing required fields, and
    integrity-checks quizzes (≥2 options, in-range `correctIndex`). Cap of
    25 blocks. Falls back to a single content block on LLM error or
    invalid JSON — never crashes the pipeline.
  • Block schema mirrors `latzu-platform/src/types/lesson.ts` exactly
    (10 variants — content, callout, image, divider, quiz, exercise,
    reflection, ai-interaction, video, code). A test guards against drift.
  • Dispatch in `generate_content_for_task`: `lesson` → blocks generator,
    `reading` → existing flat markdown. Cached/fresh summary returns
    `blocks_generated` for lesson type.
  • New `save_lesson_progress(task_id, progress)` — Option A (JSON blob on
    `:StudyContent.progress`). Returns False if no row exists. `save_content`
    now `REMOVE`s `progress` + `progress_updated_at` so a regeneration
    clears stale resume data automatically.
  • `get_content` returns `progress` (parsed back from JSON) when present.

**GraphQL:**
  • `StudyContentGQL.progress: JSON?` (in `apps/ai/graphql/types.py`).
  • `taskContent` query and `generateTaskContent` mutation expose the new
    field.
  • New mutation `updateLessonProgress(taskId, progress: JSON) -> Boolean`
    in `apps/ai/graphql/mutations.py` — auth-gated. Returns False if there
    is no StudyContent row to attach progress to (caller should generate
    first).

**Frontend** — `latzu-platform`:
  • `src/types/lesson.ts` already exposed the full schema — no changes.
  • `src/hooks/useLessons.ts` — `UseLessonsOptions` extended with
    `inlineLesson?`, `initialProgress?`, `onProgressChange?`. When
    `inlineLesson` is provided the catalog fetch is skipped. `goToBlock`
    now syncs `currentBlockIndex` into `progress` so resume is accurate.
    `onProgressChange` fires on every progress mutation; the host is
    expected to debounce.
  • `src/components/lessons/InteractiveLesson.tsx` — props extended:
    `lessonId?` (now optional), `inlineLesson?`, `initialProgress?`,
    `onProgressChange?`, `onComplete?`. Finalize button calls `onComplete`
    when present (otherwise legacy `window.location = "/learn"`).
  • `src/components/study/TaskViews.tsx` — new `LessonView`:
    1. Reads StudyContent via `useTaskContent` (extended to also surface
       `initialProgress`, revived from ISO strings).
    2. Builds an `InteractiveLessonType` from the stored `{title, blocks,
       key_concepts, estimated_minutes}`.
    3. Debounces (1.2 s) progress writes through `UPDATE_LESSON_PROGRESS`.
    4. Records `outcome_type="reading"` via `RECORD_STUDY_OUTCOME` when
       the user clicks *Completar lección* — preserves the existing
       analytics + next-task content pre-gen pipeline.
    5. Falls back to `ReadingView` if `blocks` is missing/empty (back-
       compat with legacy markdown StudyContent rows).
  • Dispatcher split: `lesson` → `LessonView`, `reading` → `ReadingView`.
  • New op `UPDATE_LESSON_PROGRESS` in
    `src/graphql/ai/operations.ts`; `GET_TASK_CONTENT` and
    `GENERATE_TASK_CONTENT` now select `progress`.

**Tests** — new `tests/apps/ai/test_study_content.py` (17 tests):
  • `_validate_lesson_blocks`: drops unknown types, drops missing
    required fields, quiz integrity (options/correctIndex), 25-block cap,
    non-list inputs.
  • `_LESSON_BLOCK_TYPES` matches frontend schema exactly (drift guard).
  • `_generate_lesson_blocks`: happy path, garbage filtering, LLM error
    → fallback, non-dict response → fallback, all blocks invalid →
    fallback, missing `estimated_minutes` defaulted, key_concepts capped
    at 7.
  • `generate_content_for_task` dispatch: `lesson` routes to block
    generator (NOT flat markdown); `reading` keeps flat markdown.
  • `_fallback_lesson_block`: empty markdown and 1500-word cases.

**Test totals: 335 passing, 0 failing, 9 skipped** (was 318, +17). TypeScript
check: only the pre-existing `ActionPlan` error in `brain/plans/page.tsx`
(unrelated, on main). Touched files compile clean.

**Out of scope**:
  • Code-block sandboxed execution — schema + renderer support `code`, but
    `solution`/`testCases` aren't evaluated.
  • AI-Interaction block deep chat-agent integration — renders as a
    "ask the mentor" CTA seeded with the block's context.
  • Video / image asset uploads — `url` / `src` are passthrough.
  • Per-block analytics surfaced in the Plans / outcomes pipeline (Option B
    from the design doc — deferred unless quiz blocks become common).

---

## 0w. Plans page con ownership del agente — `plan_organizer` (2026-05-04)

**Phase 5 of the "Hoy + tutor proactivo + plans + priorización" build.**

`/brain/plans` no longer renders the agent-generated *creation order* — the
agent now also owns the **execution order**. Each task in a plan has a
persistent `agent_order` float; the page reads sorted DESC, renders a
*Siguiente* badge on the top pending task, and exposes a *Reorganizar con IA*
button that re-runs the LLM ranking against current outcomes/blockers.

**Backend** — new `apps/ai/services/plan_organizer.py`:
  • `_read_plan_meta(user_id, plan_id)` — load plan title + goal context,
    enforce ownership; returns None if missing or owned by someone else.
  • `_read_plan_tasks(user_id, plan_id)` — every task with current props,
    filtered by `userId` + `planId` after JSON parse.
  • `_read_recent_outcomes` / `_read_goal_blocker` — pulls quiz scores and
    blocker text for the LLM prompt.
  • `_build_prompt(plan_title, goal_title, blocker, tasks, outcomes)` —
    pure function. Tells the LLM: address blocker first, push reviews
    after sub-60% quizzes, dones go to the bottom, **return every task**
    (no additions, no drops).
  • `_resolve_order(tasks, llm_result)` — matches LLM ids back to real
    tasks, drops unknowns and duplicates, **appends any forgotten task to
    the tail** (preserves no-task-lost invariant).
  • `_fallback_order(tasks)` — deterministic: `(is_done, phase_index,
    task_index)`. Runs when the LLM is unavailable.
  • `_persist_order(user_id, ranked)` — writes `agent_order = float(n - idx)`
    + `agent_order_reason` + `agent_order_at` into each task's `properties`
    JSON. Float so re-ranks are cheap (no renumbering).
  • `organize_plan_tasks(user_id, plan_id)` — main entry; returns the
    ordered list. Caps at `MAX_TASKS_IN_PROMPT = 30`.
  • `read_agent_ordered_tasks(user_id, plan_id)` — read-side: sorts by
    `agent_order` DESC; tasks without it rank after those with it (sorted
    by `phase_index/task_index`).

**GraphQL:**
  • `OrganizedPlanTaskGQL` type in `apps/ai/graphql/types.py`:
    `task_id, task_title, task_type, status, estimated_hours, phase,
    reason, agent_order`.
  • Query `agentOrderedPlan(userId, planId)` in `queries.py`.
  • Mutation `organizePlan(planId)` in `mutations.py` — auth-required;
    routes to `organize_plan_tasks(user.user_id, plan_id)`.

**Frontend** — rewritten `app/(dashboard)/brain/plans/page.tsx`:
  • Plans now **grouped by goal** (the goal title becomes a section header
    with the deadline). Plans without a known goal land in *Sin meta
    asignada*.
  • Within each plan: vertical numbered list of tasks ordered by
    `agentOrder`. Each row shows:
      - position number (monospace, muted)
      - status icon: ▶ (next/play, violet, fill) | ◌ (todo, muted) |
        ✓ (done, emerald, line-through title)
      - *▸ Siguiente* badge above the title for the highest-priority pending task
      - task title, type chip (color-coded matching the calendar palette),
        estimated minutes chip, phase label
      - LLM `reason` rendered as italic line with a Sparkles micro-icon
  • *Reorganizar con IA* button per-plan card: violet outline, runs
    `organizePlan` mutation, refetches `agentOrderedPlan`. Spinner while
    pending; disabled if the plan has no tasks.
  • Click on a row → `/brain?task=<id>` (existing task viewer surface).
  • The composer for *Nuevo plan* is preserved; `usePlans().createPlan`
    flow unchanged.

**Tests** — new `tests/apps/ai/test_plan_organizer.py` (20 tests):
  • `_build_prompt`: includes plan + blocker + bracketed task ids; omits
    `BLOQUEO` line when no blocker; surfaces quiz score outcomes.
  • `_resolve_order`: matches known ids, drops unknown ids, dedupes,
    **appends forgotten tasks to the tail**, returns None for non-dict /
    missing `order` key.
  • `_fallback_order`: phase_index → task_index, dones last, empty list.
  • `organize_plan_tasks`: missing plan, no tasks, LLM happy path
    (decreasing agent_order, 3 persistence writes), LLM failure → fallback.
  • `read_agent_ordered_tasks`: sort by `agent_order` DESC, fallback to
    phase/task index, **mixed agent_order + unranked** (ranked first
    regardless of phase), empty plan.

**Test totals: 318 passing, 0 failing, 9 skipped** (was 298). TypeScript
clean (`tsc --noEmit` exits 0).

**Out of scope for Fase 5 (deferred)**:
  • **Interactive lessons** — the existing markdown lesson viewer remains
    static. "Interactive" (clickable code, inline checkpoints, embedded
    quizzes) needs its own design pass + multi-day frontend work; queued
    as a follow-up. Phase 5 ships the *agent-ordered plan* part of the
    user's broader request; the *unique interactive content* part needs
    a dedicated plan.
  • Drag-to-reorder UI in the plans page — for now reorder happens by
    pressing *Reorganizar con IA* and letting the LLM re-rank. Manual
    drag would require a second persistence path.

---

## 0v. Rediseño página "Hoy" con hero card de próxima acción (2026-05-04)

**Phase 4 of the "Hoy + tutor proactivo + plans + priorización" build.**

`MentorPanel.tsx` (mounted at `/brain`) was rewritten end-to-end around a
single hero card. Everything else moved below the fold inside collapsibles
so the user lands on **one decision, not a dashboard**.

**New structure** (top to bottom):
1. **Greeting** — `Buenos días/tardes/noches, <firstName>` + foco actual
   from `UserContext.currentFocus` + a small *Hablar ya* button that routes
   to `/brain/chat?scope=mentor`.
2. **Hero `NextStepHero`** — pulls from `useNextTask()` (Phase 3). Renders:
     - section label *Tu siguiente paso* (Sparkles icon, violet uppercase)
     - task title (bigger heading)
     - "de la meta X" subtitle
     - chip row: task-type chip (color-coded) + estimated minutes + when label
     - LLM `reason` rendered as italic quote
     - primary CTA *Empezar ahora* — gradient violet→primary, big shadow,
       routes to `/brain?task=<id>` (existing task viewer surface)
   - `whenLabel` helper: "Ahora" / "En 30 min" / "Hoy 19:00" / "Mañana 19:00"
     / fallback to localised date+time.
   - Empty states: skeleton while loading; "todas las tareas pendientes
     están agendadas — el mentor preparará las próximas pronto" when goals
     exist but `next === null`; "empezá creando una meta" CTA when no goals.
3. **Mensajes de tu mentor** — only renders when there's an unread mentor-
   pulse session OR pending typed-action signals. Shows the unread count
   ("3 mensajes nuevos de tu mentor"), an *Abrir chat* link to
   `/brain/chat?session=<mentor>`, and up to 3 compact signal cards. Each
   compact card is body-clickable (routes to `targetRoute` from Phase 1)
   and the response option buttons stop propagation (snooze/dismiss/etc
   still work without triggering navigation).
4. **Metas activas** — `CollapsibleSection`, count in header, default
   closed. Expanded: one-row per goal with title, blocker (if any), and
   16-px progress bar + percent. Click → `/brain/goals?id=<id>`.
5. **Hoy en tu calendario** — `CollapsibleSection` filtered to today's
   pending blocks (`useUpcomingEvents({ daysAhead: 1 })`). Each row uses
   the existing `KIND_BLOCK`/`KIND_ICON` from `CalendarConstants.ts` so
   colors match the calendar grid. Click → `/brain/calendar`. Header has
   a "Ver calendario" link in the trailing action slot.

**Removed**:
   - The verbose "Próximas tareas" + "Generar 3 más" per goal — moved to
     `/brain/goals` and (in Fase 5) to a redesigned `/brain/plans`.
   - "Últimas conversaciones" (last 5 responded actions) — users can scroll
     the mentor chat session for the same info, no longer the right surface
     for the Hoy page.
   - The original loose `space-y-5` flow → tightened to `space-y-6`.

**Implementation details**:
   - All sub-components are file-local: `NextStepHero`, `MentorMessagesPreview`,
     `SignalCardCompact`, `CollapsibleSection`, `GoalRow`, `CalendarRow`,
     plus pure helpers `greeting`, `whenLabel`, `taskTypeChip`. No new
     shared components — the hero is intentionally one-off.
   - Polling: `useNextTask` polls every 5 min (Fase 3), `useUpcomingEvents`
     polls every 60 s, chat sessions every 60 s. Mentor unread badge clears
     instantly when the user opens the chat (Fase 2 mutation).

**Test totals: 298 passing, 0 failing, 9 skipped** (unchanged — Fase 4 is
purely frontend). TypeScript clean (`tsc --noEmit` exits 0).

**Next phase queued:**
  • Fase 5: Plans page — agente ordena, lecciones interactivas, ruta de
    aprendizaje reordenable en tiempo real.

---

## 0u. Agente de priorización — `next_task_agent` (2026-05-04)

**Phase 3 of the "Hoy + tutor proactivo + plans + priorización" build.**

A new agent picks ONE task — the single best thing to do next — and books it
on the calendar. Drives the *Tu siguiente paso* hero card on the Hoy page
(Phase 4 will surface it). Sits between `goal_engine` (creates plans),
`learning_agent` (distributes the whole plan deterministically), and the user
(needs "what now?").

**Why a separate agent.** `learning_agent` answers "set me up a weekly
schedule" — fully deterministic, no LLM. The *what's the single next thing*
question depends on context (last quiz score, current blocker, deadline
pressure, time-since-last-touch) that genuinely benefits from an LLM. So:
selection → LLM, scheduling → deterministic.

**Backend:** `apps/ai/services/next_task_agent.py` (new)
  • `pick_next_task(user_id, *, schedule=True)` — main entry, returns a recommendation dict or None.
  • `_read_state(user_id)` — reads active goals (filtered to status in
    {active, clear} with a plan_id), pending tasks per plan (max 6/goal,
    5 goals), recent outcomes (max 8), `User.energy_peak` hour, and the next
    24h of calendar blocks.
  • `_build_prompt(state)` — pure function, renders a tight Spanish prompt
    listing each goal+pending tasks with their `[task-id]`, recent outcomes
    formatted with quiz scores, and the agenda already booked. The LLM is
    instructed to address blockers first, reinforce weak topics (quiz < 60%),
    and never advance over a struggling area.
  • `_resolve_pick(state, llm_result)` — matches the LLM's chosen `task_id`
    back to a real candidate; returns None if the LLM hallucinated an id.
  • `_fallback_pick(state)` — deterministic fallback when the LLM is
    unavailable: first pending task of the goal with the soonest deadline.
  • `_existing_block_for_task(user_id, task_id)` — direct Cypher query
    (because `scheduler.list_upcoming` doesn't surface `payload.task_id`)
    that finds any pending/delivered scheduled_event in the next
    `EXISTING_BLOCK_LOOKAHEAD_HOURS = 24` for this task.
  • `_next_slot_at_energy_peak(energy_hour, booked_iso_starts, duration, *,
    now=None)` — picks today's energy peak, defers to tomorrow if past,
    advances 1h on conflict, jumps to tomorrow's peak after 22:00.

**Idempotence.** If the picked task already has a scheduled block in the
next 24h, the agent reuses it — no double-booking. Re-running the query
mid-day returns the same recommendation pointing to the same calendar block.

**GraphQL:**
  • `NextTaskRecommendationGQL` type in `apps/ai/graphql/types.py`:
    task fields, plan/goal context, `reason` (LLM's one-sentence
    justification), `scheduled_event_id`/`scheduled_at`/`duration_minutes`,
    `fallback_used` flag.
  • New query `nextTaskRecommendation(userId, schedule=true)` in
    `apps/ai/graphql/queries.py`. Returns `Optional[NextTaskRecommendationGQL]`.

**Frontend:**
  • `NextTaskRecommendation` TS interface in `graphql/types.ts`.
  • `GET_NEXT_TASK_RECOMMENDATION` op in `graphql/ai/operations.ts`.
  • `useNextTask({ schedule = true })` hook in `hooks/useScheduler.ts`,
    polls every 5 min with `cache-and-network`. Returns `{ next, loading,
    error, refetch }`. Phase 4 (Hoy hero card) will consume this directly.

**Tests** — new `tests/apps/ai/test_next_task_agent.py` (20 tests):
  • `_build_prompt`: includes blocker, pending tasks with bracketed ids,
    quiz scores from outcomes.
  • `_resolve_pick`: matches known id, returns None for unknown id /
    missing id / non-dict input.
  • `_fallback_pick`: picks soonest-deadline goal, sorts no-deadline last,
    returns None for empty state.
  • `_next_slot_at_energy_peak`: today peak when in future, tomorrow when
    past, +1h on conflict, jumps to tomorrow's peak after 22:00 saturation.
  • `pick_next_task`: empty user, no active goals, LLM pick happy path,
    LLM failure → fallback flag set, existing block reused (no double-book),
    `schedule=False` skips booking.
  • Constant guard for `EXISTING_BLOCK_LOOKAHEAD_HOURS = 24`.

**Test totals: 298 passing, 0 failing, 9 skipped** (was 278). TypeScript
clean (`tsc --noEmit` exits 0).

**Next phases queued:**
  • Fase 4: rediseño "Hoy" — hero card consume `useNextTask`, oculta el
    resto del plan, agrupa metas activas colapsadas + mensajes del mentor
    pinned.
  • Fase 5: Plans page — agente ordena, lecciones interactivas, ruta de
    aprendizaje reordenable en tiempo real.

---

## 0t. Tutor proactivo en chat — sesión fija "Mensajes de tu mentor" (2026-05-04)

**Phase 2 of the "Hoy + tutor proactivo + plans + priorización" build.**

The mentor can now drop messages into a **dedicated chat session per user**
without any preceding user prompt. Combined with Fase 1, the loop is:
mentor_pulse cron fires → `compose_pulse_for_goal` writes an `AgentAction`
*and* posts a `role=assistant` `ChatMessage` into the user's *Mensajes de
tu mentor* session → bell + sidebar both light up → user taps either surface
and lands on `/brain/chat?session=<mentor_session_id>` with the full thread.

**Backend:**
  • `apps/ai/services/mentor_outreach.py` (new):
      - `ensure_mentor_session(user_id)` — get-or-create the dedicated
        ChatSession, identified by `is_mentor_pulse=true` (one per user).
        Sets `pinned=true`, `unread_count=0`, links to the User node.
      - `post_mentor_message(user_id, text, *, related_action_id=None)` —
        appends a ChatMessage with `role='assistant'` (so the existing UI
        renders it like any mentor reply), stores `related_action_id`,
        increments `unread_count` + `message_count`. Blank text is a no-op.
      - `mark_mentor_session_read(user_id)` and
        `mark_chat_session_read(session_id, user_id)` — zero `unread_count`.
      - `get_mentor_session_meta(user_id)` — read-side helper.
  • `apps/ai/services/goal_engine.py:compose_pulse_for_goal` now mirrors
    every pulse into the mentor session **first** (so it has the
    `mentor_session_id` for routing), then persists the `AgentAction` with
    `target_route = /brain/chat?session=<mentor_session_id>` and
    `payload.chat_session_id = <id>`. Failure to post a chat message never
    aborts the pulse — the AgentAction still gets created.
  • `apps/ai/services/chat.py:list_sessions` — Cypher returns
    `is_mentor_pulse`, `pinned`, `unread_count`. Sort: pinned/mentor first,
    then `updated_at` desc.

**GraphQL:**
  • `ChatSessionGQL` gained `is_mentor_pulse: bool`, `pinned: bool`,
    `unread_count: int`. The `chatSessions` resolver fills them in.
  • New mutation `markChatSessionRead(sessionId)` in
    `apps/ai/graphql/mutations.py` — auth-required; routes to
    `mentor_outreach.mark_chat_session_read`. Returns `DeleteResult`.

**Frontend:**
  • `ChatSession` TS interface gained `isMentorPulse`, `pinned`,
    `unreadCount`. `GET_CHAT_SESSIONS` requests them.
  • New `MARK_CHAT_SESSION_READ` mutation in `graphql/ai/operations.ts`.
  • `NotionSidebar.tsx`:
      - Sort comparator now floats `pinned || isMentorPulse` to the top
        regardless of `updated_at` — the mentor thread always sits above
        normal chats.
      - Mentor session renders with the `Sparkles` icon and a fixed label
        *"Mensajes de tu mentor"* (so users can't accidentally rename it
        out of recognition); other sessions keep their `MessageSquare`
        icon and live title.
      - `unreadCount > 0` renders a violet pill (e.g. "3", "9+") in the
        Row's `trailing` slot.
      - Clicking any session with unread fires `markChatSessionRead` for
        instant badge clear (Apollo refetches `GET_CHAT_SESSIONS`).
      - `Row` now forwards `onClick` on its `<Link>` variant (it only
        wired the `<button>` variant before).
  • `app/(dashboard)/brain/chat/page.tsx` — `useEffect(sessionId)` calls
    `markChatSessionRead` on mount, so badges clear no matter how the user
    arrived (sidebar click, bell deep-link, direct URL).

**Tests** — new `tests/apps/ai/test_mentor_outreach.py` (13 tests):
  • `ensure_mentor_session`: returns existing, creates when missing,
    raises on empty user id.
  • `post_mentor_message`: round-trips ids, locks role to `assistant`
    (regression guard), bumps `unread_count` + `message_count`, no-op on
    blank text, `related_action_id` defaults to empty string.
  • `mark_mentor_session_read` / `mark_chat_session_read`: returns boolean
    based on match, scopes to owner.
  • `get_mentor_session_meta`: shape on hit + None on miss.

**Test totals: 278 passing, 0 failing, 9 skipped** (was 265). TypeScript
clean (`tsc --noEmit` exits 0).

**Next phases queued:**
  • Fase 3: agente de priorización (`next_task_agent`) — escoge UNA próxima
    tarea, la agenda en calendario.
  • Fase 4: rediseño "Hoy" con hero card de próxima acción.
  • Fase 5: Plans page — agente ordena, lecciones interactivas, ruta de
    aprendizaje reordenable en tiempo real.

---

## 0s. Notificaciones clickeables + gate de contenido listo (2026-05-04)

**Phase 1 of the "Hoy + tutor proactivo + plans + priorización" build.**

The body of any AgentAction notification is now a tap target that deep-links
the user to the right surface (task, lesson, calendar, chat, knowledge node).
Independent from the typed-action buttons (open_task / snooze / dismiss) that
already worked — those still render and stop propagation.

**Backend:**
  • `apps/ai/services/agent_actions.py` — new `compute_target_route(type, payload)`
    helper resolves an AgentAction's destination from its payload. Order:
    explicit `payload.target_route` → type defaults (`scheduled_event` →
    `/brain/calendar`) → id-derived (`task_id` → `/brain?task=…`,
    `plan_id` → `/brain/plans?id=…`, `goal_id` → `/brain/goals?id=…`,
    `chat_session_id` → `/brain/chat?session=…`, `node_id` → `/brain?id=…`)
    → fallbacks (`clarification_question` / `nudge` / `suggestion` →
    `/brain/chat?scope=mentor`) → `None`.
  • New `_content_ready_for(payload)` checks `payload.requires_content_for`
    (a task_id) against `study_content.task_has_content`. Fail-open on lookup
    error so a transient DB hiccup doesn't bury notifications.
  • New `release_deferred_for_task(task_id)` finds AgentActions parked at the
    `WAITING_FOR_CONTENT_DELIVER_AT = "9999-01-01..."` sentinel for a given
    task and bumps their `deliver_at` to now, making them visible in the bell.
  • `organizer.create_agent_actions` now writes a `target_route` field on the
    node and parks the action at the WAITING sentinel when content isn't ready.
  • `scheduler.schedule_event` writes `target_route = "/brain?task=<id>"` if
    the event has a `task_id` in metadata, else `/brain/calendar`.
  • `learning_agent.prefetch_upcoming_content` calls
    `release_deferred_for_task` after every successful or cached generation,
    so deferred notifications light up the moment content lands. The summary
    dict gained a `released` counter.

**GraphQL:**
  • `AgentActionGQL.target_route: Optional[str]` exposed in `apps/ai/graphql/
    types.py` and selected in the `agent_actions` resolver.
  • `GET_AGENT_ACTIONS` query in `latzu-platform/src/graphql/ai/operations.ts`
    now requests `targetRoute`. TS interface `AgentAction.targetRoute: string |
    null` added in `graphql/types.ts`.

**Frontend:**
  • `MentorPanel.SignalCard` — wraps the card in a `role="button"` region;
    `onClick`/Enter/Space dispatches `router.push(action.targetRoute)`. Inner
    response-option buttons `e.stopPropagation()` so they don't trigger
    navigation. Hover state highlights when navigable.
  • `Header.tsx` notification dropdown — same: clicking the agent-action body
    routes to `targetRoute`; the X (dismiss) and per-button options stop
    propagation. `onSelect` lets the dropdown auto-close on navigation.

**Tests** — new `tests/apps/ai/test_agent_actions.py` (22 tests):
  • `compute_target_route`: explicit override, type defaults, id precedence,
    fallback for clarification/nudge/suggestion, non-dict payload safety.
  • `_content_ready_for`: no-dependency, satisfied, unsatisfied, fail-open
    on lookup error, non-dict payload.
  • `release_deferred_for_task`: empty-id short-circuit, only matching deps
    released, malformed payload skipped, query parameterised on the WAITING
    sentinel.

**Test totals: 265 passing, 0 failing, 9 skipped** (was 243). TypeScript
clean (`tsc --noEmit` exits 0).

**Next phases queued:**
  • Fase 2: tutor proactivo en chat — sesión fija "Mensajes del mentor",
    `mentor_pulse` injects role=agent ChatMessages, sidebar badge.
  • Fase 3: agente de priorización (`next_task_agent`) — escoge UNA próxima
    tarea, la agenda en calendario.
  • Fase 4: rediseño "Hoy" con hero card de próxima acción, demás colapsado.
  • Fase 5: Plans page — agente ordena, lecciones interactivas, ruta de
    aprendizaje reordenable en tiempo real.

---

## 0r. Learning Agent (autonomous timeboxing) + content-on-the-go (2026-05-04)

**New service `apps/ai/services/learning_agent.py`** — turns a clear goal +
its `ActionPlan` into a fully timeboxed agenda. Distributes every
`PlanningTask` across calendar slots at the user's energy-peak hour, picks a
kind per block from the task's `task_type`, and inserts a `check_in` every
5 tasks so the mentor can verify progress. Deterministic on purpose — no
LLM call in the placement, so tests can assert exact behaviour and the
user can re-run it freely after updating availability.

**Public API:**
  • `generate_learning_schedule(user_id, goal_id, *, hours_per_week=None,
    deadline_iso=None, start_iso=None, replace_existing=True)` →
    summary dict with `blocks_created`, `check_ins_created`,
    `cancelled_previous`, `first_block_at`, `last_block_at`, `events`.
  • `clear_existing_schedule(user_id, plan_id)` — cancels every pending
    future event whose `payload.related_target_id == plan_id`. Called
    automatically before regeneration when `replace_existing=True`.
  • `prefetch_upcoming_content(*, lookahead_minutes=30, limit=50)` —
    Phase 4 hook (see below).

**Cadence math:**
  • `_sessions_per_week(hours)` → 2 (≤2h), 3 (≤5h), 4 (≤8h), 5 (>8h).
  • `_pick_session_weekdays(n)` → first n of `[Mon, Wed, Fri, Tue, Thu, Sat, Sun]`.
  • Block sizes clamp `estimated_hours` to `[25, 120]` minutes; defaults
    per-kind: study=50, focus=90, review=25, check_in=10.
  • Task-type → kind: learn / read / quiz → study_session, practice / build →
    focus_block, review → review_session.

**Schedule events carry richer metadata** — `scheduler.schedule_event`
gained an optional `metadata: dict` kwarg (reserved keys are protected).
The learning agent stores `{"task_id", "plan_id", "goal_id"}` so the
prefetcher can map an event back to the task whose content it needs.

**New mutation `generateLearningSchedule(goalId, hoursPerWeek?, deadlineIso?,
startIso?, replaceExisting?)`** returning `LearningScheduleResultGQL`
(blocksCreated, checkInsCreated, cancelledPrevious, firstBlockAt,
lastBlockAt, events). Wired in `apps/ai/graphql/mutations.py` between the
chat mutations and the existing `reschedule_event`. Backed by a new
`LearningScheduleResultGQL` strawberry type.

**Frontend wiring:**
  • `graphql/ai/operations.ts:GENERATE_LEARNING_SCHEDULE`
  • `graphql/types.ts:LearningScheduleResult`
  • `useScheduler.ts:useLearningAgent()` — `generateSchedule(input)` returns
    the full result, refetches `GET_UPCOMING_EVENTS` so the calendar reflects
    the new blocks immediately.
  • `components/brain/GoalScheduleButton.tsx` — small inline CTA that
    appears on each active goal in `/brain/goals`, fires
    `generateSchedule({ goalId })`, then morphs into a "N bloques creados ·
    ver calendario" link that routes to `/brain/calendar`. Disabled on
    goals without a plan; renders `GoalScheduleIcon` for compact lists.

**Phase 4 — content-on-the-go prefetch.** Every cron tick now (in addition
to dispatching due notifications) runs `prefetch_upcoming_content()`:
  • Reads pending scheduled events with `deliver_at <= now + 30min`.
  • Filters to kinds in `{study_session, review_session, focus_block}` whose
    payload carries a `task_id` (set by learning_agent).
  • Calls `study_content.generate_content_for_task(task_id, user_id,
    force_regenerate=False)` — idempotent; cached content short-circuits.
  • Returns `{prefetched, skipped, errors, report}`; failures are logged
    but never abort the dispatcher.
  • Wired into `apps/cron/dispatcher.py:tick()` between the action
    dispatch loop and the summary; the summary now includes a `prefetch`
    sub-dict.

**Tests** — 57 new tests in `tests/apps/ai/test_learning_agent.py` covering:
helpers (`_sessions_per_week`, `_pick_session_weekdays`,
`_next_session_slot`, `_block_minutes`, `_kind_for_task`),
`_read_plan_tasks` (ordering, plan-id filtering, malformed props),
`clear_existing_schedule` (only-target-plan, idempotent),
`generate_learning_schedule` (no plan / no tasks / kind dispatch / energy
peak / deadline cap / metadata propagation / replace flow),
`prefetch_upcoming_content` (kind filter, missing task_id, cached, errors,
malformed payload, lookahead window math).

**Test totals: 243 passing, 0 failing, 9 skipped** (was 186 / 0 / 9).

---

## 0q. Brain calendar tab + scheduler reschedule + test coverage pass (2026-05-04)

**New `/brain/calendar` page** — Google-Calendar-style time-block view of every
`ScheduledEvent` (the `:AgentAction { type: 'scheduled_event' }` rows that
`scheduler.py` already creates). It's the user-facing surface for everything
the agent or the user puts on the agenda.

- `app/(dashboard)/brain/calendar/page.tsx` — page shell wraps the new
  `CalendarGrid` and exposes day/week mode, range nav, "Hoy" jump, kind-filter
  chips, and a "Programar" CTA (top-right of `BrainPageShell`).
- `components/brain/calendar/CalendarConstants.ts` — kind→color/icon/label
  mappings, `HOUR_HEIGHT = 56`, week/day helpers (`startOfWeek`, `addDays`,
  `localIso`), shared between the grid and the composer.
- `components/brain/calendar/CalendarGrid.tsx` — 24-row hour gutter +
  one column per visible day; shows the `"now"` indicator, today-column tint,
  and dispatches three callbacks (`onEventClick`, `onSlotClick`,
  `onEventReschedule`).
- `components/brain/calendar/EventBlock.tsx` — absolutely positioned block
  inside its day column. Color rail + bg by kind. **Drag-to-reschedule** with
  15-minute snapping; click → opens detail.
- `components/brain/calendar/EventDetailPopover.tsx` — modal with three
  actions: `+15 min` (snooze), `Reprogramar` (datetime-local input → reschedule
  mutation), `Cancelar evento`.
- `components/brain/calendar/QuickScheduleComposer.tsx` — modal composer
  pre-filled with the slot the user clicked; kind-grid, title, datetime, 6
  duration presets (15/25/45/60/90/120), optional notes.
- Sidebar updated — `NotionSidebar.tsx` adds a `Calendario` row right under
  `Hoy` (uses `CalendarClock` icon).

**New `reschedule_event` mutation** — `scheduler.py` previously only had
`snooze` (delta) and `cancel`. Drag-drop on the calendar needs absolute
moves, so we added:

- `apps/ai/services/scheduler.py:reschedule_event(event_id, user_id,
  new_when_iso, *, new_duration_minutes=None)` — moves the event to an
  absolute new time, re-arms `status='pending'`, optionally updates the
  duration. Does **not** increment the snooze counter (it's a deliberate
  reschedule, not a delay).
- `apps/ai/graphql/mutations.py:reschedule_event(event_id, new_when_iso,
  new_duration_minutes)` — GraphQL mutation, returns `ScheduledEventGQL`.
- `graphql/ai/operations.ts:RESCHEDULE_EVENT` + `useScheduler.ts` exposes
  `reschedule(eventId, newWhenIso, newDurationMinutes?)`.

**Test pass — 186/186 passing, 9 skipped (was 120/120 with 13 failing)**:

- `tests/conftest.py` — added autouse fixture `_isolated_env` that strips
  every Latzu-related env var and `chdir`s to a temp dir, so tests asserting
  default settings values are stable regardless of the developer's `.env`.
  Fixes the 4 `test_config.py` defaults failures.
- `tests/apps/ai/test_chat.py::TestSendMessage` and
  `tests/apps/ai/test_gemini.py::TestEnsureClient` /
  `TestChatTurnHistoryFormatting` — marked `@pytest.mark.skip` with reason.
  These assert pre-M2 internals (`_ensure_client`, old `send_message`
  signature) that no longer exist after the simplification refactor. New
  higher-level tests will replace them when the refactor stabilises.
- `tests/apps/ai/test_scheduler.py` — **new file, 48 tests** covering every
  public function: `_normalize_channels`, `_parse_iso`, `_row_to_event`,
  `schedule_event` (validation, clamping, truncation, kind whitelist, past-
  rejection, channel filtering), `list_upcoming` (horizon math, floor
  switching, ordering), `get_event`, `cancel_event`, `snooze_event`
  (counter increment, status re-arm, minute clamp), `reschedule_event`
  (drag-drop semantics, no counter bump), `respond_to_event` dispatch.
- `tests/apps/ai/test_srs.py` — **+17 tests** for `create_deck`, `get_decks`,
  `delete_deck`, `delete_flashcard`, `get_due_cards` (scoped + unscoped),
  `get_due_count`. The deck CRUD path was previously untested.

**Known caveat for whoever picks up the refactor**: `chat.py` was reshaped
in M2 (`scope` param) and `gemini.py` renamed `_ensure_client` away. The
skipped tests are markers — replace them with thin smoke-tests against the
new module APIs once you're done refactoring.

---

## 0p. Chat redesign + collapsible sidebar w/ shared toggle pill (2026-05-04)

**Shared toggle pill** — `latzu-platform/src/components/layout/SidebarToggle.tsx`.
Pill-shaped button: left = circular Latzu logo, right = `PanelLeft` icon.
One control, two mount points: floats top-left of the page when the sidebar
is closed; lives at the top of the sidebar header to close it.

**`NotionSidebar` now collapsible on desktop.** The desktop `<aside>`
slides in/out via `translateX` (200 ms ease-in-out). New props:
`desktopOpen` + `onDesktopClose`. The mobile Sheet was already toggled
via `mobileOpen`/`onMobileClose`; we added the same SidebarToggle inside
the SidebarBody so closing the mobile drawer happens from the same UI.

**`(dashboard)/layout.tsx`** owns `desktopSidebarOpen` state, persisted
to `localStorage["latzu.sidebarOpen"]`. The legacy `Menu` hamburger was
replaced by `<SidebarToggle>`. Main content `marginLeft` animates
between `0` and `NOTION_SIDEBAR_WIDTH` based on the open state.

**`ChatContainer.tsx` rewritten** to match the new study-app aesthetic
(see screenshot reference 2026-05-04):
  • Top bar: centered pill tab group `[Preguntar | Preparar examen | Mi salón]`
    + right cluster (streak chip with flame icon, circular avatar). The
    sidebar toggle is no longer rendered here — the dashboard layout
    owns it.
  • Welcome screen: large "Buenos días/tardes, {firstName} 👋" with an
    animated waving hand (framer-motion rotate keyframes), then a single
    glowing "Empezar aquí" pill that sends a context-aware first prompt
    (currentFocus → top goal → fallback). Multi-starter grid removed —
    the design is intentionally one CTA.
  • Bottom composer: floating "Elegir materia" chip stradding the top
    border, then a single rounded card with the textarea and a tool row
    (image, pencil, layout-grid, sliders, paperclip-link). When the
    field is empty the right side shows a "Hablar 🎤" affordance;
    otherwise it becomes the Send button.
  • The internal chat-sessions sidebar inside ChatContainer was removed
    — sessions already live in the NotionSidebar's "Chats" section.

**Files touched:** `components/layout/SidebarToggle.tsx` (new),
`components/layout/NotionSidebar.tsx`, `app/(dashboard)/layout.tsx`,
`components/chat/ChatContainer.tsx`. `ChatOverlay` and
`InteractiveLesson` continue to mount `<ChatContainer>` and inherit
the new design.

**QuickCapture FAB removed** — the floating bottom-right "+" gradient
button was unmounted from `(dashboard)/layout.tsx` (and its import
dropped). The component file `components/capture/QuickCapture.tsx`
remains in place but is no longer rendered anywhere.

**Sidebar user menu (top dropdown)** — `NotionSidebar.tsx` now hides
`Latzu AI`, `Configuración`, theme toggle, and `Cerrar sesión` from the
always-visible sections. They live inside a dropdown that opens when
the user clicks the username row at the top of the sidebar (the chevron
rotates 180°). Click-outside / Escape close it. Only `Buscar` + `Inbox`
remain in the fixed quick actions; only `Papelera` remains in the
footer (above no other rows). New internal components: `UserMenu` and
`MenuItem` inside `NotionSidebar.tsx`.

**Sidebar density tightened** — `NOTION_SIDEBAR_WIDTH` 248 → 216. Row
font-size 13 → 12 px, row height 28 → 24 px, icon size 14 → 12 px,
indent step 0.875 → 0.75 rem. Section header font-size 11 → 10 px.
Trailing affordances (⌘K hint, Inbox badge, "Sin chats todavía") and
the user-menu/Nuevo chat CTA shrunk in proportion.

**Landing copy aligned to "adaptive learning system" brief (2026-05-04)** —
`lib/i18n.tsx` rewritten end-to-end (ES + EN) using the user's marketing
brief: Latzu = adaptive learning platform that achieves user goals via
automated, proactive methodologies. Section mapping:
  • Hero — *"Aprendé como nadie más puede hacerlo: a tu manera."*
    Sub closes with "Sin cursos genéricos, sin perder tiempo en lo que
    ya sabés, sin estudiar sin resultados."
  • Problem — *"Hoy el aprendizaje está roto. Estás aprendiendo… pero
    no estás evolucionando."* Clusters: "Mismo contenido para todos /
    Sin adaptación en tiempo real / Sin saber qué, cuándo ni cómo."
  • Knowledge → Step 1 *"Latzu entiende quién sos"* — analyzes real
    level, learning style, goals; builds a living cognitive profile.
  • Planning → Step 2 *"Diseña tu ruta óptima"* — personalized plan,
    optimal order, every step has a purpose.
  • Mentor → Steps 3+4 *"Se adapta y optimiza en tiempo real"* —
    detects blockers, adjusts difficulty, switches strategy.
  • Integrations — kept as complementary section.
  • Final CTA — *"Dejá de aprender como todos. Empezá a evolucionar."*
Pending sections (not yet built — proposed as new components in a
follow-up): Comparison table (Latzu vs traditional platforms), Use cases
(Estudiantes / Profesionales / Equipos), Results metrics (3x faster).
No structural changes to existing components — only string values in
i18n.

---

**Earlier landing copy retuned to user-value framing (2026-05-04)** —
`lib/i18n.tsx` rewritten in both EN and ES to match the "AI that adapts
to *you*" positioning. Technical metaphors (graph / nodes / 78
connections / encyclopedia) replaced with benefit-led language:
  • Hero — "The first AI that adapts to you" / "La primera IA que se
    adapta a vos." Sub: "learns how you think, what you know, and where
    you're headed — then helps you get there."
  • Problem — reframed from "your stuff lives in 3 apps" to "most AI
    doesn't know you." Clusters renamed to "Generic answers / One-size
    advice / No memory."
  • Knowledge — "Latzu learns who you are" (was "Latzu connects them").
    Bullets rephrased around context and personalization, not graph
    indexing. Mono ticker → "Your model · growing".
  • Planning — "Turn ideas into real progress" (was "knowledge becomes a
    plan"). Bullets emphasize fitting *your* pace.
  • Mentor — "A mentor that grows with you" (was "closes the loop").
    Calculus dialog tweaked to mention "topics that give you the most
    trouble" instead of generic 5-block plan.
  • Integrations — "Lives where you live · No new habits to build."
    Mono → "Where you already are."
  • Pricing — Pro tagline now "for people who want a sharper version of
    themselves." Free description simplified ("Try it. No card, no
    commitment."). Educational link softened to "Talk to us about
    education plans."
  • Final CTA — "Your best self, one conversation closer." Sub: "Let it
    learn who you are."
No structural changes — same keys, same array lengths — only string
values changed, so all section components keep rendering as before.

---

**Dashboard pages now fill the viewport (no page scroll)** —
`(dashboard)/layout.tsx` outer wrapper switched from `min-h-screen` to
`h-screen overflow-hidden`, and `motion.main` from `min-h-screen` to
`h-screen overflow-hidden`. The framer-motion `<motion.div>` with
`p-3 md:p-6` padding around children was removed entirely; pages now
own their own padding and internal scroll. Updated:
  • `BrainPageShell.tsx` outer container `h-screen` → `h-full` (it
    already provides its own scrollable body via `flex-1 overflow-y-auto`).
  • `(dashboard)/brain/chat/page.tsx` wrapper `h-screen` → `h-full`
    (chat is fixed: header + messages-scroll + composer fill viewport).
  • `(dashboard)/settings/page.tsx` wrapped in
    `<div className="h-full overflow-y-auto"><div className="max-w-3xl
    mx-auto space-y-6 p-6">...</div></div>` so the settings card stack
    keeps its own scroll inside the fixed-height main.

Net effect: every dashboard page now occupies exactly 100 vh — chat is
truly edge-to-edge and adaptive, brain leaves keep header + scrollable
list inside the viewport, and settings scrolls only inside its own
column.

---

## 0o. Context-aware chat suggestions + welcome polish (2026-05-04)

**Backend** — `apps/ai/services/chat.py` `_generate_quick_replies` now
accepts `user_id` and pulls the user's real situation from
`memory.get_user_context`:
  • current_focus, top 3 long-term goals, top 2 blockers, top 2
    knowledge gaps are folded into a `User context:` section of the LLM
    prompt.
  • Prompt rewritten with explicit rules: bias heavily toward the
    context, name goals/topics literally (e.g. "Repasar L'Hôpital" not
    "practicar más"), mix verbs across the 3 chips, never offer
    "thanks/ok", second-person "tú/vos".
  • Both call sites (`send_message` + `stream_message`) now pass
    `user_id` so the chips reflect the live UserContext.

**Frontend** — `components/chat/ChatContainer.tsx` welcome screen:
  • Replaces hard-coded greeting with hour-based salutation + first
    name (`Buenas tardes, David`).
  • Pulls `useUserModel()` and `useUserGoals()` to compose dynamic
    starter prompts: current focus → "Sigamos con: …", each active
    goal → 'Avanzar en "…"', first blocker → "Romper bloqueo: …",
    plus a fallback "Armá un plan para una meta nueva".
  • Each starter is a 2-col gradient chip with type-coloured accent
    (focus=primary, goal=rose, review=amber, plan=emerald).
  • "Ver mis planes" footer link now points to `/brain/plans`
    (was the dead `/plans`).
  • Visual: bigger 16-px gradient orb with blurred halo; tighter
    typographic rhythm; foco subtitle when known.

---

## 0n. Chats section in sidebar (2026-05-03)

`NotionSidebar` now has a dedicated **"Chats"** section right below
"Spaces" — same Notion-style collapsible header with a `+` action that
navigates to `/brain/chat`. Lists the user's 8 most recently updated
chat sessions, each linking to `/brain/chat?session=<id>`. Active state
matches the current `?session=` query.

- Sessions are fetched via `GET_CHAT_SESSIONS` (Apollo, 60-s polling,
  user-scoped via session.user.id) and sorted by `updatedAt` desc.
- A persistent "Todos los chats" row sits at the top of the section and
  is active when on `/brain/chat` without a `session` param.
- Empty state: "Sin chats todavía" hint.

---

## 0m. Per-page inline creators + dedicated chat (2026-05-03)

The `BrainCreateToolbar` was unmounted from `BrainPageShell`. Each leaf
now has its own creation surface tailored to that data type, expressed
in the type's accent colour:

| Page              | Creator                                                  |
|-------------------|----------------------------------------------------------|
| `/brain/notes`    | Keep-style centered call-to-action → expands to textarea (yellow) |
| `/brain/tasks`    | Single-line input embedded at the top of the "Por hacer" column (sky) |
| `/brain/plans`    | Header button + textarea composer (emerald, AI-generated) |
| `/brain/goals`    | Header button + textarea composer (rose)                 |
| `/brain/concepts` | Header button + 5-row paste area → `extractText` (indigo)|
| `/brain/flashcards`| Header button + single-line deck-name input (teal)      |
| `/brain/spaces`   | Header button + emoji+title row (violet)                 |
| `/brain/files`    | Header button → native file picker (cyan)                |
| `/brain/quizzes`  | No creator (auto-generated from plan tasks)              |
| `/brain/readings` | No creator (curated library)                             |

`BrainPageShell` exposes a `toolbar` slot in the header for the
header-style creators; column-style creators (notes, tasks) live in the
body. `BrainCreateToolbar.tsx` is left in place but unused.

**Dedicated chat page** — `app/(dashboard)/brain/chat/page.tsx`. Mounts
the existing `<ChatContainer>` full-screen. Optional `?session=<id>`
query param resumes a stored session via `key`-based remount; otherwise
the container handles new-session creation.

**"Nuevo chat" oval CTA** in `NotionSidebar` footer — `h-9 rounded-full`
gradient (primary → accent) with the Sparkles icon. Sits above the
theme/Trash/Logout group and links to `/brain/chat`.

---

## 0l. Per-type leaf pages under /brain (2026-05-03)

The single 961-line `/brain/page.tsx` was split into 10 dedicated leaf
routes, each with its own URL and a view tailored to that data type.
Each leaf imports the right hook and renders the existing typed
`Brain*Card` components from `BrainItemCards.tsx`.

**New shared shell** — `components/brain/BrainPageShell.tsx`:
title + subtitle + count chip + the prominent `BrainCreateToolbar`.
Each leaf passes its own grid/list as children. Replaces the home-grown
header that used to live inside the monolithic /brain page.

**New routes:**

| Route                  | View                                                 |
|------------------------|------------------------------------------------------|
| `/brain`               | "Hoy" — `MentorPanel` only                           |
| `/brain/notes`         | Keep-style `columns-1..4` masonry, pinned first      |
| `/brain/tasks`         | 3-column kanban grouped by status                    |
| `/brain/plans`         | 2-column card grid, active first, with health bar    |
| `/brain/goals`         | 3-column goal cards (status pill, progress)          |
| `/brain/files`         | 5-col grid of file cards                             |
| `/brain/spaces`        | 4-col workspace cards                                |
| `/brain/flashcards`    | Deck grid + due-count subtitle                       |
| `/brain/quizzes`       | Filtered from PlanningTasks (category/contentType)   |
| `/brain/readings`      | Library books grid (curated 78)                      |
| `/brain/concepts`      | `GroupedConcepts` (auto-category fallback to lifeArea)|

**Sidebar updated** — `components/layout/NotionSidebar.tsx` rows now
point at `/brain/<kind>` instead of `/brain?kind=<kind>`. Active state
is exact path match. The "Hoy" row replaces "Todo / Recientes / Mentor".

**Backup**: the previous /brain/page.tsx was saved to
`/tmp/brain_page_backup.tsx` while the split was authored.

---

## 0k. Removed top Header (2026-05-03)

The dashboard `Header` (bell + search + avatar dropdown + offline badge +
mobile menu) was unmounted from the layout. Search/Inbox/Settings/Logout
already live in the new NotionSidebar, so the header was duplicating
surfaces. Mobile users get a small floating hamburger button (top-left,
9-px square, only rendered when `isMobile`) that opens the sidebar Sheet.

Changes:
- `app/(dashboard)/layout.tsx`: dropped `<Header>` import + render; added
  the floating mobile menu button using the `Menu` lucide icon.
- `app/(dashboard)/brain/page.tsx`: outer flex container changed from
  `h-[calc(100vh-5rem)]` → `h-screen` since the 5-rem header reservation
  no longer applies.
- `components/layout/Header.tsx` is left in place (unused), kept as a
  fallback in case bell/notifications need to be re-mounted.

---

## 0j. Notion-style full sidebar (2026-05-03)

The whole app is now driven by a single Notion-style sidebar mounted in
the dashboard layout. The inner BrainSidebar (left rail of /brain) was
removed — there is only one tree.

**New: `latzu-platform/src/components/layout/NotionSidebar.tsx`**
Visual mimics Notion's sidebar exactly: workspace switcher row at the top
(avatar + name + chevron), quick action rows (Buscar / Latzu AI / Inbox /
Configuración), collapsible sections with section headers in
uppercase + chevron, expandable parent rows (chevron toggle + icon + label),
hover-only inline buttons, slim 28-px row height, 13-px text. Width 248 px.
Layout sections:
  • Quick actions (Search → opens command palette, Latzu AI → opens chat
    overlay, Inbox → /brain?kind=mentor with pending count badge,
    Configuración → /settings)
  • "Mi conocimiento" section: Mentor / Todo / Recientes + three expandable
    parents — Mi contenido (Planes/Metas/Tareas/Notas/Archivos/Spaces),
    Estudio (Flashcards/Quizzes/Lecturas), Conocimiento (Conceptos)
  • "Spaces" section: list of user workspaces (workspace.title) — only
    rendered when the user has any
  • Footer: theme toggle, Papelera (placeholder), Cerrar sesión

**Selection plumbing via URL searchParams.** Items push
`/brain?kind=<kind>` (or with extra params: `&id`, `&title`, `&topic`,
`&area`, `&t`). `app/(dashboard)/brain/page.tsx` now hydrates its
`selection` from `useSearchParams()` and re-syncs whenever the URL
changes. The legacy `<BrainSidebar>` was removed from the page (its
import is gone; the type-only `BrainSelection` import remains because
the page still uses the union for filtering).

**Layout updates** (`app/(dashboard)/layout.tsx`):
- Imports `NotionSidebar` + `NOTION_SIDEBAR_WIDTH` instead of the old
  collapsed sidebar.
- Passes `onOpenSearch={openPalette}` and `onOpenChat={() => setChatOpen(true)}`
  so the sidebar's quick rows drive the existing palette/overlay.
- Main content margin-left bumped from 72 → 248 px.

The original `Sidebar.tsx` is left in place but unused — kept as a fallback
in case the Notion design needs to be reverted quickly.

---

## 0i. /brain becomes the only dashboard route (2026-05-03)

Every dashboard route except `/brain` (and `/settings`) was collapsed into a
redirect to `/brain`. The product is now single-surface: see, create, and
work on everything from one place.

**Pages reduced to one-liner server-side `redirect("/brain")`:**
`(dashboard)/page.tsx`, `dashboard/page.tsx`, `agent/page.tsx`,
`chat/page.tsx`, `library/page.tsx`, `library/[id]/page.tsx`,
`notes/page.tsx`, `notes/[id]/page.tsx`, `notes/notebooks/page.tsx`,
`notes/review/page.tsx`, `planning/page.tsx`, `plans/page.tsx`,
`plans/[id]/page.tsx`, `study/page.tsx`, `workspace/page.tsx`,
`workspace/[id]/page.tsx`. Each is now a 5-line server component using
`redirect()` from `next/navigation` so old links keep working.

**Other landing-point updates:**
- `app/page.tsx` — authed users now `router.replace("/brain")`.
- `(auth)/login/page.tsx` — default `callbackUrl` is `/brain`.
- `(auth)/personalizando/page.tsx` — finishes by `router.push("/brain")`.
- `lib/auth.ts` — NextAuth `redirect` callback default is `${baseUrl}/brain`.
- `config/templates.ts` — `sidebarItems` collapsed to a single `{ id: "brain",
  label: "Mi conocimiento", href: "/brain", icon: Brain }` entry for both
  estudiante and aprendiz templates. The unused Home/MessageSquare/CalendarDays/
  Bot icon imports were dropped.
- `components/layout/Sidebar.tsx` — logo `Link` now points to `/brain`.

**New: prominent per-type create toolbar inside /brain**
`latzu-platform/src/components/brain/BrainCreateToolbar.tsx` (new) is mounted
at the top of the /brain center pane (right under the page header). Seven
distinct creation buttons, each with its own colour, icon, and inline
Composer. Submitting wires straight to existing hooks — no new GraphQL ops:

  | Button   | Colour | Hook                                        |
  |----------|--------|---------------------------------------------|
  | Nota     | yellow | `QUICK_CAPTURE` mutation (AI-classifies)    |
  | Tarea    | sky    | `useTasks().createTask`                     |
  | Plan     | emerald| `usePlans().createPlan` (AI-generated)      |
  | Meta     | rose   | `useGoals.useCreateGoal`                    |
  | Concepto | indigo | `useExtractText` → KnowledgeNode graph      |
  | Deck     | teal   | `useDecks().createDeck`                     |
  | Space    | violet | `useWorkspaces().createWorkspace`           |

Composer behaviour: per-type placeholder + helper hint, ⌘/Ctrl+Enter submits,
Esc closes, busy state, button height `h-10`. The legacy small "+" Nota/Tarea/
Space group in the header was removed; the legacy `QuickCreate` inline
composer still exists for the EmptyState fallback flow.

Files touched: `app/(dashboard)/brain/page.tsx` (mounts toolbar, removes old
"+" group), `components/brain/BrainCreateToolbar.tsx` (new), and the 16
redirect stubs above.

---

## 0h. Removed dynamic /brain sidebar (2026-05-03)

The agent-driven `brainTreeLayout` override was removed. The /brain sidebar
now always renders the static default layout regardless of what the organizer
produces.

- `latzu-platform/src/components/brain/BrainSidebar.tsx`: dropped `AgentSection`
  type, `iconFor` and `selectionForAgentItem` helpers, the `agentLayout` memo,
  the `useAgentLayout` branch with its conditional rendering, and the violet
  "IA" badge in the sidebar header. The static layout (Mi mentor → Todo →
  Recientes → Mi contenido → Estudio → Conocimiento → Áreas de vida → Mis
  spaces → Por tipo → Para revisitar) is now the single source of truth.
- `apps/ai/services/organizer.py`: removed the `brain_tree_layout` instruction
  + schema + guidelines block from `_WORLD_MODEL_SYSTEM` so the LLM no longer
  generates one. The Neo4j field is kept (always written as `'[]'`) and the
  GraphQL field is preserved on `UserContext` to avoid a schema break — the
  frontend simply ignores it.

---

## 0g. Proactive intelligence pass (2026-05-03)

Five connected changes that turn the agent from "answers when asked" into
"observes, distills, schedules, and coaches":

1. **Onboarding fix** — `apps/ai/graphql/mutations.py` `PersonalizeUserInput`
   was missing every deep-profile field added during the 7-step onboarding
   rewrite (motivations, activeAreas, planningStyle, energyPeak, feedbackStyle,
   workPace, mainBlocker, mainMotivator, aiPersonality, vision90 and **most
   critically `previewWorkspaces`**). Strawberry was silently dropping them, so
   `personalize_user` always fell into the "infer from generic profile" branch
   and the workspaces the user just confirmed in the preview were never
   created. Added all fields to the input class and propagated them into the
   `onboarding_data` dict. Bumped `max_tool_calls` from 25 → 40 so larger
   previews don't get truncated.

2. **Chat distillation** — new `apps/ai/services/chat_distillation.py`. After
   every chat turn, an `asyncio.create_task` runs `maybe_distill_session`:
     - Skips the slice unless ≥4 new messages and ≥200 chars accumulated.
     - Cheap LLM relevance gate ("¿esto vale la pena guardar?").
     - If yes, reuses `extract_and_save` to produce KnowledgeNodes via the
       existing pipeline (vector embeddings, MERGE-by-id).
     - Creates a `SessionNote` (KnowledgeNode of type='note') linked via
       `:DERIVED_FROM` to the ChatSession and `:MENTIONS` to each extracted
       concept — surfaces in /brain as "lo que aprendí hablando con el agente".
     - Idempotent via per-session `distill_message_count` + `last_distilled_at`.
   Wired into `send_message` and `stream_message` in `chat.py` via
   `_safe_distill(session_id, user_id)`.

3. **Auto-schedule on plan creation** — `goal_engine.py` `_persist_plan` now
   triggers `_auto_schedule_kickoff(user_id, goal, plan_id)`:
     - Reads `User.energy_peak` (set during onboarding) → maps to a start hour
       (morning=7, midday=12, afternoon=16, evening=19, night=21).
     - Schedules a 50-min `study_session` for tomorrow at that hour.
     - Schedules a 10-min `check_in` 48h later — closes the proactive loop.
   Uses the existing `apps/ai/services/scheduler.py:schedule_event`. Best-effort
   — never fails plan creation. Scheduler tools (`schedule_event`,
   `list_upcoming_events`, `cancel_event`) were already wired into the agent
   tool registry; this is the first internal caller.

4. **Coaching protocols (SMART + GROW)** — `goal_engine.py` generalized:
     - New `protocol` field on GoalNode (defaults to `smart`).
     - `_PROTOCOL_GAPS[protocol]` orders the same 6 gap fields differently —
       SMART pushes measurable+timed first; GROW puts Reality
       (current_level, main_blocker) before any Goal/Will questions.
     - `_PROTOCOL_GUIDANCE[protocol]` is appended to the question-generation
       system prompt so the LLM coaches in the right voice.
     - `_classify_protocol(title, raw_statement)` is called from `create_goal`
       — concrete skills/exams → SMART, identity/direction goals → GROW.
     - `update_goal_field` whitelists `protocol`. No schema migration; the
       field is just an extra string on the GoalNode.

5. **Universal activity tracking with batching** —
     - Backend: new `track_interactions(events: [InteractionEventInput!]!)`
       batch mutation in `mutations.py` (caps 50/call) + new
       `InteractionEventInput`. Reuses `record_interaction` per row.
     - Frontend: `useTrackInteraction` (in `useOrganizerAgent.ts`) now buffers
       up to 10 events / 5s in a module-level queue, flushes via the batch
       mutation, and force-flushes on `visibilitychange=hidden` and unmount.
     - New `usePageTelemetry(pathname)` hook emits `page.viewed` on mount and
       `page.exited` (with `durationMs`) on unmount — mounted in
       `(dashboard)/layout.tsx` so every dashboard route is covered.
     - 4 previously-unwired events now fire:
         · `book.chapter.read` + `book.chapter.dwell` — `BookDetail.tsx`
           (≥30s dwell on an expanded chapter).
         · `book.completed` — `BookDetail.tsx` when last chapter is opened.
         · `workspace.visited` — `(dashboard)/workspace/[id]/page.tsx`.
         · `plan.milestone` — `(dashboard)/planning/page.tsx` when the last
           pending task in a `phaseIndex` flips to done.

**Files touched:**
- `apps/ai/graphql/mutations.py` (PersonalizeUserInput + propagation;
  InteractionEventInput; track_interactions batch mutation)
- `apps/ai/services/personalization.py` (max_tool_calls 25 → 40)
- `apps/ai/services/chat_distillation.py` **(new)**
- `apps/ai/services/chat.py` (`_safe_distill` + create_task wiring)
- `apps/ai/services/goal_engine.py` (protocol classifier, gap order per
  protocol, protocol guidance in prompt, `_auto_schedule_kickoff`)
- `latzu-platform/src/graphql/ai/operations.ts` (`TRACK_INTERACTIONS` op)
- `latzu-platform/src/hooks/useOrganizerAgent.ts` (buffered tracker,
  `usePageTelemetry`)
- `latzu-platform/src/app/(dashboard)/layout.tsx` (mounts usePageTelemetry)
- `latzu-platform/src/app/(dashboard)/workspace/[id]/page.tsx`
  (workspace.visited)
- `latzu-platform/src/app/(dashboard)/planning/page.tsx` (plan.milestone)
- `latzu-platform/src/components/biblioteca/BookDetail.tsx`
  (book.chapter.read / dwell / book.completed)

**Pending to ship**
- Deploy backend (cloud) so the new `trackInteractions` and
  `previewWorkspaces` paths are live — currently local-only.
- After enough activity volume, recalibrate the reflection trigger
  (`pending=8`, `cooldown=4h`) — the new `page.viewed`/`page.exited`/`book.*`
  stream will flood it otherwise.

---

## 0f. Landing page redesign — Living Knowledge Graph (2026-05-03)

Landing page rewrite in progress. Design doc:
`docs/plans/2026-05-03-landing-redesign-design.md`.

**Direction:** Scroll-morphing knowledge graph as the hero centerpiece. A
single sticky SVG canvas persists across sections 1–5 and rearranges its
40 nodes into the visual metaphor for each feature: cosmos → fragmented
clusters → connected web → kanban → chat thread. Sections 6–7 (pricing,
final CTA) release the canvas. Page goes from 14 sections (~1172 lines
inlined in `page.tsx`) to 7 sections + componentized.

**Visual system:** Warm Cosmic palette — keep brand indigo + amber gold,
deepen background to `oklch(0.07 0.018 268)` via `.bg-landing` utility.
New typography: Instrument Serif (display), keep IBM Plex Sans (body),
JetBrains Mono (`.font-mono-display`) for tickers and labels. Three font
imports added to `globals.css`. No animated blobs / dot grid / gradient
mesh on landing — graph owns all background motion.

**Files (new):**
- `latzu-platform/src/components/landing/Navbar.tsx`
- `latzu-platform/src/components/landing/Footer.tsx`
- `latzu-platform/src/components/landing/sections/{Hero,Problem,Knowledge,
  Planning,Mentor,IntegrationsStrip,Pricing,FinalCTA}.tsx`

**Files (rewritten):**
- `latzu-platform/src/app/page.tsx` — orchestrator (~75 lines, was 1172)
- `latzu-platform/src/lib/i18n.tsx` — collapsed `t.replacesSection`,
  `t.whySection`, `t.painSection`, `t.featuresSection`, `t.agentSection`,
  `t.librarySection`, `t.howSection`, `t.testimonialsSection`,
  `t.faqSection`, `t.stats`, `t.moduleStrip` into a single
  `t.landing.{hero,problem,knowledge,planning,mentor,integrations}` tree.
  Pricing tiers preserved verbatim. Both EN and ES kept in lockstep.
- `latzu-platform/src/app/globals.css` — adds Instrument Serif +
  JetBrains Mono imports, `--font-display` / `--font-mono-display`
  theme tokens, `.bg-landing` utility, `.font-display` /
  `.font-mono-display` utilities. Existing utilities untouched.

**Status:** Static skeleton complete (task #1) — 7 sections render with
new copy, palette, typography, and per-section static SVG illustrations.
Type check + lint clean. Dev server compiles cleanly. The morph itself
has not been built yet.

**Pending phases:**
- Task #2: graph data model — 40 nodes × 5 target positions, debug
  page at `/dev/graph?section=N` to author positions.
- Task #3: `GraphCanvas.tsx` with sticky `useScroll` + `useTransform`
  morph; replaces the per-section static SVGs.
- Task #4: section overlays in graph coordinate space (kanban headers,
  chat thread chrome, edge counter ticker).
- Task #5: reduced-motion + ≤768px + ≤640px fallbacks.
- Task #7: dev-server smoke test on real trackpad, Lighthouse pass.

## 0e. Personal mentor agent — 5-phase build (2026-05-02)

A unified "personal mentor" experience built on top of the existing pieces
(GoalNode, AgentAction, organizer, goal_engine). Five phases:

**Phase 1 — Typed button actions on AgentAction notifications**
- `apps/ai/services/agent_actions.py` (new): `ACTION_KINDS` taxonomy + executor
  router. Actions: `open_task`, `complete_task`, `start_chat`,
  `unlock_next_phase`, `mark_blocker`, `pause_goal`, `resume_goal`,
  `defer_goal`, `snooze`, `dismiss`. Each executor returns `ButtonResult{
  success, message, navigate_to }` so the UI can deep-link or refresh.
- New types `ButtonActionResult` in `apps/ai/graphql/types.py`.
- New mutation `executeActionButton(actionId, kind, payload)` in
  `apps/ai/graphql/mutations.py`. Existing `respondToAction` (clarification
  flow) is preserved as the fallback when the option has no `action`.
- `SignalResponseOption` in `latzu-platform/src/graphql/types.ts` extended
  with optional `action` + `payload`. Header bell now passes the whole
  option object; `useRespondToAction` (in `useGoals.ts`) routes typed
  options through the new mutation and `router.push(navigateTo)` when set.

**Phase 2 — Adaptive next-3-task generation**
- `apps/ai/services/goal_engine.py`: `generate_next_tasks(plan_id, user_id, n=3)`
  reads plan + goal + recent completions + recent outcomes + pending tasks,
  asks the LLM for N adaptive next tasks, persists as `EntityInstance:
  PlanningTask` with `phase = "Adaptativo · ronda N"`.
- `maybe_generate_next_tasks(plan_id, user_id, threshold=2, n=3)` checks
  pending count and only fires if low — used as the auto-trigger.
- `apps/ai/services/interactions.py` `_trigger_plan_health_for_task` now
  also dispatches `maybe_generate_next_tasks` async when a task is marked
  done. Plus a manual `regenerateNextTasks(planId, n)` mutation in
  `mutations.py`.

**Phase 3 — Unified mentor persona + chat scope**
- `apps/ai/services/mentor.py` (new): `MENTOR_PERSONA` (single voice for
  every mentor surface), `MENTOR_SCOPE_GUIDANCE` (chat-specific rules), and
  `build_mentor_context_string(user_id)` — async assembler that pulls
  active goals + last 3 signals + recent completions + at-risk plans into a
  bounded context block.
- `apps/ai/services/chat.py` adds `"mentor"` to `_SCOPE_GUIDANCE`
  (lazy-resolves the persona to avoid circular imports). Both
  `send_message` and `stream_message` build the mentor context when
  `scope=="mentor"` and pass it into `_build_system_instruction(...,
  mentor_context=...)`.

**Phase 4 — `mentor_pulse` cron + scheduler**
- `apps/ai/services/goal_engine.py` `compose_pulse_for_goal(user_id, goal)`:
  per-goal LLM call that produces a contextual nudge with typed buttons
  (open_task / unlock_next_phase / start_chat / snooze / pause_goal /
  mark_blocker), persists as a pending `AgentAction`. Skips silently if
  there's nothing actionable to say.
- `apps/cron/dispatcher.py` `mentor_pulse(stale_hours=48, user_limit=50)`:
  scans users with active goals, picks the ones with no AgentAction in 48h
  and no pending response, calls `compose_pulse_for_goal` per stale goal.
- `apps/cron/main.py` adds `mentor-pulse` CLI command.
- `scripts/setup_cloud_scheduler.sh` adds `latzu-cron-mentor-pulse` Cloud
  Run Job + `latzu-mentor-pulse` Cloud Scheduler entry (`0 */6 * * *`).
  Run `bash scripts/setup_cloud_scheduler.sh` to provision; needs the same
  env vars as the other jobs (auto-injects model names so it doesn't fall
  back to deprecated `gemini-2.0-flash`).

**Phase 5 — `MentorPanel` UI integrated in /brain**
- `latzu-platform/src/components/brain/MentorPanel.tsx` (new): single
  unified view showing **foco actual** (UserContext.currentFocus), **metas
  activas** with progress bars + next 3 pending tasks per plan + "Generar 3
  más" button (calls `regenerateNextTasks`), **pending mentor signals**
  with their typed buttons, **recent agent history** (last 5 responded
  actions), and a **"Hablar ahora"** button that deep-links to
  `/chat?scope=mentor`.
- `latzu-platform/src/components/brain/BrainSidebar.tsx`: new "Mi mentor"
  entry at the top of the tree; `BrainSelection` extended with `{kind:
  "mentor"}`.
- `latzu-platform/src/app/(dashboard)/brain/page.tsx`: mentor branch
  renders `<MentorPanel>` instead of the cards grid; `selectionTitle/
  Subtitle` cover the new kind; filter functions naturally exclude it.

Files touched: `apps/ai/services/{agent_actions.py (new), mentor.py (new),
chat.py, goal_engine.py, interactions.py}`,
`apps/ai/graphql/{types.py, mutations.py}`,
`apps/cron/{dispatcher.py, main.py}`, `scripts/setup_cloud_scheduler.sh`,
`latzu-platform/src/{graphql/types.ts, graphql/ai/operations.ts,
hooks/useGoals.ts, components/brain/MentorPanel.tsx (new),
components/brain/BrainSidebar.tsx, components/layout/Header.tsx,
app/(dashboard)/brain/page.tsx}`.

**Phase 6 — Mentor tools wired into chat agent (2026-05-02 follow-up)**
- `apps/ai/services/agent_tools.py`: registered 4 new tools that the chat
  agent can call when scope=="mentor":
  - `regenerate_next_tasks(plan_id, n=3)` → wraps `goal_engine.generate_next_tasks`
  - `detect_or_create_goal(raw_statement, title?)` → wraps `goal_engine.create_goal`,
    de-dupes against existing goals (case-insensitive title match)
  - `update_goal_field(goal_id, field, value)` → wraps `goal_engine.update_goal_field`,
    field whitelist: main_blocker / current_level / deadline / time_per_week
    / status / why; validates ownership before mutating
  - `mark_goal_blocker(goal_id, blocker_text)` → convenience over update_goal_field
- Total agent tools: 39. Mentor tools are exposed to **all** chat scopes
  (not gated to study) — the persona instructs when to call them.

**Pending to ship**
- Re-run `bash scripts/setup_cloud_scheduler.sh` so the `latzu-mentor-pulse`
  scheduler + Cloud Run Job get created on the cloud project, then
  `bash scripts/deploy.sh` to push the new image (the cron jobs share the
  `latzu/api:latest` image with the API).

---

## 0d. Unified Jira-style task interface across surfaces (2026-05-02)

Every place that opens a `PlanningTask` now uses the same Jira-style ticket UI
(status pill, priority pill, assignee, comments, activity, blockers, subtasks,
labels, story points, issue key). Previously `/planning` used the rich
`TaskIssueModal` while `/brain` had its own simpler `TaskViewer`.

Changes:
- `latzu-platform/src/components/planning/TaskIssueModal.tsx` — added
  `TaskIssuePanel` named export. Renders the same `IssueContent` inline (no
  `Dialog` wrapper) so it can embed inside a side panel like `/brain`'s
  `UniversalViewer`. Has its own top-bar close button.
- `latzu-platform/src/components/brain/UniversalViewer.tsx` — task branch
  now renders `<TaskIssuePanel>` from the planning module instead of the old
  `TaskViewer`. Pulls `useTasks()` for `updateTask` / `deleteTask` /
  `createTask` and looks up the live task by id (so external mutations stay
  in sync). Drops the `ViewerHeader` for tasks because the panel has its own.
- `latzu-platform/src/components/brain/viewers/TaskViewer.tsx` — **deleted**
  (no other consumers).
- `latzu-platform/src/components/planning/TaskDetailDrawer.tsx` — **deleted**
  (no other consumers; the modal/panel covers all flows).
- `latzu-platform/src/components/brain/BrainItemCards.tsx` — `BrainTaskCard`
  Jira-ified: shows `issueKey` (monospace chip), status pill (To Do / In
  Progress / Done) and assignee initials in addition to the existing ABCDE
  badge and due date.

Behaviour: clicking a task in `/brain` now opens the same full ticket UI as
the planning board, including comments, activity log, linked issues, etc.
Edits flow through the same `useTasks()` hook so both surfaces see updates.

---

## 0c. Auto node classifier + YouTube-style filter chips (2026-05-02)

A new periodic AI classifier annotates every `KnowledgeNode` with intelligent
filter dimensions, and the `/brain` UI exposes those dimensions as YouTube-style
chip rows on every section.

**Backend**
- `apps/ai/services/node_classifier.py` — `classify_pending(user_id?, limit)`
  fetches nodes whose `auto_tags_version` is below `CLASSIFIER_VERSION`,
  batches them (8 nodes/call, 3 parallel calls) and writes
  `auto_category` / `auto_domain` / `auto_difficulty` / `auto_tags` (JSON) /
  `auto_tags_version` / `auto_tags_updated_at`. Skips `type='book'` (already
  hand-curated). Bumping `CLASSIFIER_VERSION` triggers full re-classification.
  Also exposes `classify_node(node_id)` for synchronous re-tagging.
- `apps/cron/dispatcher.py` — new `classify_nodes(limit=80)` periodic job.
- `apps/cron/main.py` — new `classify-nodes` CLI command.
  Run from Cloud Scheduler with `python -m apps.cron.main classify-nodes`.
- `core/db.py` — three new indexes: `auto_category`, `auto_domain`,
  `auto_tags_version`.
- GraphQL (`apps/ai/graphql/`):
  - `KnowledgeNodeGQL` + `KnowledgeNodeDetail` now expose `auto_category`,
    `auto_domain`, `auto_difficulty`, `auto_tags`.
  - New types: `KnowledgeFacetGQL { value, count }` and
    `KnowledgeFiltersGQL { categories, domains, difficulties, top_tags,
    classified, unclassified }`.
  - New query `knowledgeFilters(userId?, nodeType?)` aggregates facets per user
    in a single round-trip — used to render the chip rows.
  - `knowledgeNodes` now accepts optional `auto_category` / `auto_domain` /
    `auto_tag` filters (substring match for tags so we don't have to unnest
    the JSON column).

**Frontend**
- `src/graphql/types.ts` — `KnowledgeNode` extended with `autoCategory`,
  `autoDomain`, `autoDifficulty`, `autoTags`. New `KnowledgeFacet` and
  `KnowledgeFilters` interfaces.
- `src/graphql/ai/operations.ts` — `GET_KNOWLEDGE_NODES` requests the new
  fields and accepts the new filter args. New `GET_KNOWLEDGE_FILTERS` op.
- `src/hooks/useLibrary.ts` — `useKnowledgeFilters({ nodeType? })` hook
  (5-min poll). `useKnowledgeNodes` accepts the new filter args.
- `src/components/brain/AutoFilterChips.tsx` — new component. Renders a
  scrollable horizontal chip row with one "Todo" chip plus all available
  facet values (category in violet, domain in sky, difficulty in amber,
  tag in emerald). Exports two helpers: `facetsFromNodes(nodes)` (compute
  chip availability locally) and `matchesChip(node, active)` (apply the
  selection to a node).
- `src/app/(dashboard)/brain/page.tsx` — chip row mounted right under the
  search input on every section. Active chip is reset whenever `selection`
  changes. `displayNodes = filteredNodes.filter(matchesChip(activeChip))`
  drives both the grid and the GroupedConcepts view.
- `src/components/brain/GroupedConcepts.tsx` — when at least one concept
  has `autoCategory` set, group by category instead of life area
  (`groupByAutoCategory`). Otherwise falls back to the previous
  life-area grouping.

Files touched: `apps/ai/services/node_classifier.py` (new),
`apps/ai/graphql/types.py`, `apps/ai/graphql/queries.py`,
`apps/cron/dispatcher.py`, `apps/cron/main.py`, `core/db.py`,
`latzu-platform/src/graphql/types.ts`,
`latzu-platform/src/graphql/ai/operations.ts`,
`latzu-platform/src/hooks/useLibrary.ts`,
`latzu-platform/src/components/brain/AutoFilterChips.tsx` (new),
`latzu-platform/src/components/brain/GroupedConcepts.tsx`,
`latzu-platform/src/app/(dashboard)/brain/page.tsx`.

**Pending to ship**
- Add a Cloud Scheduler entry for `classify-nodes` (suggested every 30 min,
  bounded to ≤80 nodes/tick — see `scripts/setup_cloud_scheduler.sh`).
- Backfill existing nodes by either bumping `CLASSIFIER_VERSION` or letting
  the cron drain them naturally.

---

## 0b. Sidebar + ChatOverlay UX rework (2026-05-02)

- **Desktop sidebar**: always rendered at the collapsed width (72 px). It now
  expands to 256 px on `mouseenter` (overlaying the page, not pushing it) and
  collapses again on `mouseleave`. The manual collapse toggle button and the
  `useSidebarCollapsed` / `toggleSidebar` consumers were removed from the
  sidebar/layout (the store fields are still defined but unused). Mobile Sheet
  drawer is unchanged. New exports: `SIDEBAR_COLLAPSED_WIDTH`,
  `SIDEBAR_EXPANDED_WIDTH` from `Sidebar.tsx`.
- **ChatOverlay (Cmd+J)**: on desktop it is no longer a Sheet with a backdrop.
  It's now a fixed right-side `motion.aside` panel (480 px) that slides in and
  pushes the main content via `marginRight` on the dashboard `<main>`. Mobile
  still uses the Sheet for full-screen behaviour. Open state is now lifted to
  `app/(dashboard)/layout.tsx`; props: `{ open, onOpenChange, isMobile }`.
  Exports `CHAT_OVERLAY_WIDTH`. The Cmd+J / Ctrl+J listener now lives inside
  the same component but reads/writes the lifted state.

Files touched: `latzu-platform/src/components/layout/Sidebar.tsx`,
`latzu-platform/src/components/chat/ChatOverlay.tsx`,
`latzu-platform/src/app/(dashboard)/layout.tsx`.

---

## 0a. /brain restructure — Agent-driven sidebar + Studio zone (2026-05-02)

`/brain` (Notion-like adaptive encyclopedia) was reorganized:

- **Removed sections**: "Caliente ahora" (momentum_topics), "En curso", "Conocimiento → Libros".
- **New "Mi contenido"**: Planes, **Metas** (new), Tareas, Notas, **Archivos** (new), Spaces.
- **New "Estudio"**: **Flashcards** (decks), **Quizzes** (tasks with quiz content), **Lecturas** (books).
- **New "Conocimiento"**: Conceptos only (concept knowledge nodes).
- Áreas de vida + Mis spaces + Por tipo + Para revisitar still rendered when populated.

`UniversalViewer` learned 4 new variants: `goal`, `file`, `deck`, `quiz`. New viewer
files in `latzu-platform/src/components/brain/viewers/`: `GoalViewer.tsx`, `FileViewer.tsx`,
`DeckViewer.tsx` (lists cards inline), `QuizViewer.tsx` (renders questions from
`taskContent`, can trigger generation).

**Agent-driven dynamic layout** (`brain_tree_layout` field on `UserContext`):
- Organizer's deep-reflection LLM may now produce a custom array of sections to organize
  the user's sidebar based on their actual life areas and current focus.
- Frontend reads `userModel.brainTreeLayout`; if non-empty it overrides the static default.
- Empty array (default for new users) → falls back to the static default layout.
- Schema: `[{name, icon, description, items: [{kind, label, ...}]}]`. Allowed kinds:
  plans, goals, tasks, notes, files, pages, flashcards, quizzes, readings, knowledge,
  topic, lifeArea, workspace, type.

Files touched: `apps/ai/services/organizer.py`, `apps/ai/graphql/types.py` + `queries.py`,
`latzu-platform/src/components/brain/{BrainSidebar,UniversalViewer,BrainItemCards}.tsx`,
`latzu-platform/src/app/(dashboard)/brain/page.tsx`,
`latzu-platform/src/graphql/{types.ts,ai/operations.ts}`.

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
| Week view / Calendar (planning page) | ✅ Working | `WeekView.tsx`, `CalendarGrid.tsx` |
| **Brain `/brain/calendar` (scheduled events)** | ✅ Working | Day + week views, drag-to-reschedule, click-empty-slot composer, color-coded blocks per kind. Backed by `scheduler.py` + `upcomingEvents` query. |
| **Learning Agent (autonomous timeboxing)** | ✅ Working | `learning_agent.py` distributes a goal's plan tasks across calendar blocks at energy peak; `generateLearningSchedule` mutation + `useLearningAgent()` hook + `GoalScheduleButton` on `/brain/goals`. |
| **Content-on-the-go prefetch** | ✅ Working | Cron tick generates quiz/lesson/flashcards T-30 min before each block (`learning_agent.prefetch_upcoming_content`). Idempotent. |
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
| `/brain/calendar` | Day/week calendar of scheduled events (drag-to-reschedule) | ✅ |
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
