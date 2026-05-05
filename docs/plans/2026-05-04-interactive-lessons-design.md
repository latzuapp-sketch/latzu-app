# Interactive Lessons — Design Pass (Phase 5a)

> Status: **proposed** — needs sign-off before implementation.
> Created: 2026-05-04
> Related: deferred from Phase 5 (`LATZU_PROJECT_CONTEXT.md` §0w → "Out of scope for Fase 5").

## What we already have

- **Frontend block schema** — [src/types/lesson.ts](../../latzu-platform/src/types/lesson.ts): `LessonBlock` discriminated union of 10 variants (content, callout, image, divider, quiz, exercise, reflection, ai-interaction, video, code), plus `LessonProgress` with `currentBlockIndex`, `completedBlocks[]`, `quizScores`, `exerciseSubmissions`, `reflections`.
- **Frontend renderer** — [InteractiveLesson.tsx](../../latzu-platform/src/components/lessons/InteractiveLesson.tsx) (959 lines) renders every block type, handles per-block progress, TTS, navigation. Currently unused by the task viewer.
- **Backend persistence** — `StudyContent` node keyed by `task_id` with `content_type` + JSON `content` (`apps/ai/services/study_content.py`).
- **Outcome persistence** — `:StudyOutcome` node, recorded via `record_study_outcome` (`apps/ai/services/study_outcomes.py`). Today: one outcome per lesson at the end (`outcome_type="reading"`).

## What is missing

1. Backend `_generate_lesson` emits flat markdown, not a `LessonBlock[]`.
2. Dispatcher [TaskViews.tsx:982-984](../../latzu-platform/src/components/study/TaskViews.tsx#L982-L984) routes both `reading` and `lesson` to `ReadingView`. `InteractiveLesson` is never reached from the task surface.
3. No per-block progress persistence — `LessonProgress` lives only in component state.

## Plan

### Step 1 — Backend: structured-lesson generator (~half day)

`apps/ai/services/study_content.py`:

- Add `_generate_lesson_blocks(topic, plan_context, adaptation_notes) -> dict` that returns `{title, blocks: LessonBlock[], key_concepts, estimated_minutes}`.
- Single LLM call with `generate_json`, prompt requests a JSON object with a `blocks` array conforming to the existing 10-variant schema. Mirror the schema in the prompt as Spanish field hints.
- Validate: drop unknown block types, drop blocks missing required fields, hard cap at 25 blocks.
- Keep `_generate_lesson` (markdown) intact for `content_type="reading"`. Branch in `generate_content_for_task`:
  - `lesson` → `_generate_lesson_blocks`
  - `reading` → `_generate_lesson` (current markdown)
- Persist via `save_content` unchanged — JSON blob already supports either shape.

**Tests** in `tests/apps/ai/test_study_content.py`:
- happy path returns blocks list, all valid types
- unknown block types are dropped
- malformed LLM response → fallback to a 1-block content lesson (don't crash the pipeline)
- `_build_adaptation_notes` already covered — no change

### Step 2 — Frontend: dispatcher + content shape (~1–2 hrs)

[TaskViews.tsx](../../latzu-platform/src/components/study/TaskViews.tsx):

- Split the dispatcher branches: `lesson` → new `LessonView`, `reading` → existing `ReadingView` unchanged.
- `LessonView` is a thin adapter over the existing `InteractiveLesson` component:
  - reads via `useTaskContent` (existing GET_TASK_CONTENT/GENERATE_TASK_CONTENT path),
  - shapes `content` (`{title, blocks, key_concepts, estimated_minutes}`) into the `InteractiveLesson` props,
  - falls back to `ReadingView` if `blocks` is missing or empty (back-compat for old StudyContent rows),
  - on lesson completion → fires `RECORD_STUDY_OUTCOME` with `outcome_type="reading"` (preserves existing analytics + next-task content pre-gen).

### Step 3 — Per-block progress persistence (~half day)

Two options — recommend **Option A** unless you want quiz analytics:

- **Option A (minimal)** — store `LessonProgress` as a JSON blob on `StudyContent` (`progress` field, keyed by `user_id`). One write per chapter advance, debounced. No new node label, no schema migration. Resumes user mid-lesson.
- **Option B (richer)** — new `:LessonBlockOutcome` node per quiz/exercise block, linked to the parent `:StudyContent`. Surfaces inline-quiz scores in the SRS pipeline alongside flashcard review history. Bigger change — defer unless quiz blocks are common.

Tests:
- progress write/read roundtrip
- resume returns last `currentBlockIndex`
- regenerate (`forceRegenerate=true`) clears progress

### Step 4 — Wire & verify

- Run backend tests: `pytest tests/apps/ai/test_study_content.py`
- Run frontend type check: `cd latzu-platform && npx tsc --noEmit`
- Manual: open a `lesson`-type task in `/brain?task=<id>`; confirm InteractiveLesson renders with blocks; advance past last block; confirm StudyOutcome row exists; reload task to confirm progress resumed.
- Update `LATZU_PROJECT_CONTEXT.md` with the new section under §0 Phase 5a.

## Out of scope for this pass

- Code-block execution (CodeChallenge runner). Schema supports it, renderer renders it, but no sandboxed runtime — leave `solution`/`testCases` unevaluated.
- AI-Interaction block deep integration with the chat agent — render it as a "ask the mentor about X" CTA that opens chat with seeded prompt.
- Video block uploads — assume `url` is a YouTube/external link.

## Decisions needed before coding

1. **Step 3 option A or B?** Default: A.
2. **Reading vs lesson default for new tasks** — agent_tools today defaults `content_type` to `"lesson"` when omitted. Keep? (Lesson now means "interactive blocks", reading means "long-form markdown".) If yes, the agent should learn to pick `reading` for passages it wants narrated end-to-end.
3. **Back-compat for existing `StudyContent` rows** stored as `{title, content (markdown)}`: render via `ReadingView` fallback inside `LessonView` — confirmed in plan, just flagging it.

## Estimated effort

~1.5–2 days end-to-end if Option A is chosen. Bulk of risk is the LLM prompt for structured blocks (Step 1) — we should iterate there before touching the frontend.
