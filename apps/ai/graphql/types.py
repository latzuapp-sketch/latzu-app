"""Strawberry GraphQL types for the AI Service."""

from typing import Optional

import strawberry
from core.graphql_types import DeleteResult  # noqa: F401 — re-exported




# ─── Chat types ───────────────────────────────────────────────────────────────

@strawberry.type
class ChatMessageGQL:
    role: str
    content: str
    timestamp: Optional[str] = None


@strawberry.type
class ChatSessionGQL:
    session_id: str
    title: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    message_count: int = 0
    is_mentor_pulse: bool = False
    """True for the dedicated *Mensajes de tu mentor* session — there's exactly
    one per user. The frontend pins it at the top of the chat list."""
    pinned: bool = False
    unread_count: int = 0
    """Increments every time the agent posts a proactive message; reset to 0
    when the user opens the session via ``markChatSessionRead``."""


@strawberry.type
class ChatEventGQL:
    """A real-time event streamed by the agent subscription during a chat turn."""
    # "tool_start" | "tool_complete" | "reply" | "done"
    event_type: str
    # tool_start / tool_complete
    tool_name: Optional[str] = None
    args: Optional[strawberry.scalars.JSON] = None
    result: Optional[strawberry.scalars.JSON] = None
    status: Optional[str] = None  # "success" | "error"
    # reply / done
    reply: Optional[str] = None
    session_id: Optional[str] = None
    sources: Optional[strawberry.scalars.JSON] = None
    quick_replies: Optional[list[str]] = None


@strawberry.type
class ToolCallGQL:
    """A single tool call executed by the AI agent during a chat turn."""
    tool_name: str
    args: strawberry.scalars.JSON
    result: strawberry.scalars.JSON
    status: str  # "success" | "error"


@strawberry.type
class SendMessageResult:
    session_id: str
    reply: str
    sources: strawberry.scalars.JSON
    actions: list[ToolCallGQL]
    quick_replies: list[str] = strawberry.field(default_factory=list)


@strawberry.type
class SessionHistoryResult:
    session_id: str
    messages: list[ChatMessageGQL]


# ─── Extraction types ─────────────────────────────────────────────────────────

@strawberry.type
class ExtractionResult:
    content_type: str
    nodes_created: int
    relationships_created: int
    summary: str
    source_ref: str


# ─── YouTube types ────────────────────────────────────────────────────────────

@strawberry.type
class YouTubeResult:
    video_id: str
    content_type: str
    nodes_created: int
    relationships_created: int
    summary: str


# ─── Knowledge / Biblioteca types ────────────────────────────────────────────

@strawberry.type
class LibraryBookChapterGQL:
    title: str
    content: str


@strawberry.type
class LibraryBookExerciseGQL:
    prompt: str
    type: str  # "reflection" | "action"


@strawberry.type
class LibraryBookGQL:
    """A curated book from the Latzu library, stored as a KnowledgeNode."""
    id: str           # Neo4j node id: "book::atomic-habits"
    book_id: str      # Short id: "atomic-habits"
    title: str
    author: str
    year: int
    category: str
    cover_gradient: str
    pages: int
    read_minutes: int
    summary: str
    overview: str
    tags: list[str]
    insights: list[str]
    chapters: list[LibraryBookChapterGQL]
    analysis: str
    critiques: list[str]
    exercises: list[LibraryBookExerciseGQL]
    ai_context: str


@strawberry.type
class KnowledgeNodeGQL:
    id: str
    name: str
    type: str
    content: str
    source_ref: Optional[str] = None
    properties: Optional[str] = None  # JSON string
    # Auto-classifier output (populated by node_classifier cron)
    auto_category: Optional[str] = None
    auto_domain: Optional[str] = None
    auto_difficulty: Optional[str] = None
    auto_tags: Optional[str] = None  # JSON string array


@strawberry.type
class KnowledgeRelationshipGQL:
    """A directed relationship involving a KnowledgeNode."""
    rel_type: str
    node_id: str
    node_name: str
    node_type: str
    direction: str  # "outgoing" | "incoming"


@strawberry.type
class KnowledgeNodeDetail:
    """Full node data including its relationships."""
    id: str
    name: str
    type: str
    content: str
    source_ref: Optional[str] = None
    relationships: list[KnowledgeRelationshipGQL]
    auto_category: Optional[str] = None
    auto_domain: Optional[str] = None
    auto_difficulty: Optional[str] = None
    auto_tags: Optional[str] = None


@strawberry.type
class KnowledgeNodeList:
    items: list[KnowledgeNodeGQL]
    total: int


@strawberry.type
class KnowledgeStatsGQL:
    total_nodes: int
    total_relationships: int
    node_types: list[str]
    source_refs: list[str]


@strawberry.type
class KnowledgeFacetGQL:
    """One value of an auto-classifier facet (used to build chip rows)."""
    value: str
    count: int


@strawberry.type
class KnowledgeFiltersGQL:
    """Aggregated filter values across the user's KnowledgeNodes."""
    categories: list[KnowledgeFacetGQL]
    domains: list[KnowledgeFacetGQL]
    difficulties: list[KnowledgeFacetGQL]
    top_tags: list[KnowledgeFacetGQL]
    classified: int
    unclassified: int


# ─── Personalisation types ────────────────────────────────────────────────────

@strawberry.type
class UserMemoryGQL:
    """AI-generated learning profile for a user."""
    user_id: str
    summary: str
    interests: list[str]
    knowledge_gaps: list[str]
    learning_style: str
    session_count: int
    message_count: int
    updated_at: Optional[str] = None


@strawberry.type
class RecommendationGQL:
    """A KnowledgeNode recommended for a user."""
    id: str
    name: str
    type: str
    content: str
    source_ref: Optional[str] = None
    connection_strength: int   # how many of user's nodes point to this
    reason: str                # "graph_traversal" | "interest_match"


@strawberry.type
class UserStatsGQL:
    """Aggregate stats for a user's personalised knowledge graph."""
    owned_nodes: int
    owned_relationships: int
    session_count: int
    message_count: int


# ─── Briefing & Serendipity types ────────────────────────────────────────────

@strawberry.type
class DailyBriefingGQL:
    headline: str
    message: str
    suggestion: str
    mood: str
    notes_due: int
    active_plans: int
    generated_at: str


@strawberry.type
class SerendipityNodeGQL:
    id: str
    name: str
    type: str
    content: str
    source_ref: Optional[str] = None


@strawberry.type
class QuickCaptureResultGQL:
    type: str          # note | task | reminder
    saved: bool
    summary: str
    raw_title: Optional[str] = None
    raw_content: Optional[str] = None
    priority: Optional[str] = None
    due_hint: Optional[str] = None


# ─── Spaced Repetition types ─────────────────────────────────────────────────

@strawberry.type
class DeckGQL:
    id: str
    user_id: str
    name: str
    description: str
    color: str
    created_at: str
    card_count: int
    due_count: int
    new_count: int


@strawberry.type
class FlashcardGQL:
    id: str
    deck_id: str
    front: str
    back: str
    ease_factor: float
    reps: int
    interval: int
    due_date: str
    created_at: str
    last_reviewed_at: Optional[str] = None
    source_node_id: Optional[str] = None
    # Note display metadata
    color: str = "default"
    pinned: bool = False
    archived: bool = False
    is_checklist: bool = False
    labels: str = "[]"
    updated_at: Optional[str] = None
    deck_name: Optional[str] = None


@strawberry.type
class DueCountGQL:
    total: int


# ─── Personalization types ────────────────────────────────────────────────────

@strawberry.type
class PersonalizationResult:
    workspaces_created: int
    pages_created: int
    knowledge_nodes_created: int
    message: str


# ─── Study agent types ────────────────────────────────────────────────────────

@strawberry.type
class RecordOutcomeResult:
    outcome_id: str
    recorded: bool


@strawberry.type
class StudyContentGQL:
    task_id: str
    content_type: str       # quiz | flashcard | lesson | reading | practice
    content: strawberry.scalars.JSON  # structured content dict
    based_on_outcome: Optional[str] = None
    generated_at: str
    # Per-block lesson progress (Phase 5a — interactive lessons). Null until
    # the user advances at least one block. Shape mirrors `LessonProgress`
    # in latzu-platform/src/types/lesson.ts.
    progress: Optional[strawberry.scalars.JSON] = None


# ─── Button action result ────────────────────────────────────────────────────

@strawberry.type
class ButtonActionResult:
    """Result of executing a typed button action on an AgentAction.

    `navigate_to` is an optional frontend route the UI should push after a
    successful execution (deep-link to a task, open chat with context, etc).
    """
    success: bool
    message: str = ""
    navigate_to: Optional[str] = None


# ─── Organizer agent: unified action type ────────────────────────────────────

@strawberry.type
class AgentActionGQL:
    """A single proactive action from the agent — graph mutation or user message.

    Replaces the prior AgentIntent + FocusSignal split. One Neo4j label
    (:AgentAction), one GQL type, one inbox.
    """
    id: str
    user_id: str
    type: str
    """Action type. Graph mutations: tag_node, link_nodes, create_workspace,
    create_workspace_page, move_to_workspace, surface_connection, archive_stale,
    merge_nodes, create_synthesis_node, create_life_area, link_to_life_area,
    build_hierarchy, update_task_priority, update_task_due, deprecate_node.
    User messages: reminder, insight, warning, milestone, suggestion, nudge,
    celebration, redirect, clarification_question."""
    title: str
    description: str
    payload: str          # JSON string with action-specific params

    visibility: str       # silent | ambient | inline | urgent
    """Where this surfaces in the UI. silent = auto-applied graph mutation;
    ambient = bell + inbox; inline = inside chat dock or page chip; urgent = toast."""

    requires_response: bool = False
    response_options: str = "[]"      # JSON array of {value, label}

    risk: str = "low"     # low | medium | high (for graph mutations)
    status: str           # pending | applied | dismissed | failed | responded
    deliver_at: str       # ISO timestamp — agent-decided

    target_route: Optional[str] = None
    """Frontend route the user lands on when tapping the notification body.
    e.g. ``/brain/tasks/abc``, ``/brain/calendar``, ``/brain/chat?session=xyz``.
    Independent of typed-action buttons; null means "no canonical destination,
    surface the message inline only"."""

    related_node_ids: str = "[]"     # JSON array
    user_response: Optional[str] = None
    responded_at: Optional[str] = None
    was_effective: Optional[bool] = None

    created_at: str
    updated_at: str


@strawberry.type
class OrganizedPlanTaskGQL:
    """A single task in a plan, ranked by the agent (Phase 5)."""
    task_id: str
    task_title: str
    task_type: str
    status: str
    estimated_hours: float
    phase: str
    reason: str
    """One-sentence justification from the LLM for this task's position
    (empty when the deterministic fallback ran)."""
    agent_order: float
    """Higher = higher priority. Persistent across reads."""


@strawberry.type
class NextTaskRecommendationGQL:
    """The single next task the priority agent recommends right now.

    Drives the *Tu siguiente paso* hero card on the Hoy page. ``None`` means
    the user has no actionable pending tasks across active goals."""
    task_id: str
    task_title: str
    task_type: str
    estimated_minutes: int

    plan_id: str
    plan_title: str
    goal_id: str
    goal_title: str

    reason: str
    """LLM-generated single-sentence justification, e.g. *"Tu último quiz de
    límites fue 40% — toca repasar antes de avanzar"*."""

    scheduled_event_id: Optional[str] = None
    scheduled_at: Optional[str] = None
    duration_minutes: int = 0

    fallback_used: bool = False
    """True when the LLM was unavailable and we returned the deterministic
    fallback (first pending task of the goal with the soonest deadline)."""


@strawberry.type
class InteractionStatsGQL:
    total_events: int
    unique_targets: int
    event_types: list[str]
    last_reflection: Optional[str] = None


@strawberry.type
class RecordInteractionResult:
    event_id: str
    recorded: bool


@strawberry.type
class ActionResult:
    """Result of mutating an AgentAction (apply / dismiss / respond)."""
    action_id: str
    success: bool


# ─── Smart organizer types ────────────────────────────────────────────────────

@strawberry.type
class UserModelGQL:
    """Persistent mental model of the user, maintained by the organizer agent."""
    user_id: str
    life_areas: str               # JSON: [{name, description, node_ids, strength, last_active}]
    current_focus: str
    long_term_goals: str          # JSON array of strings
    momentum_topics: str          # JSON array of strings
    stale_areas: str              # JSON array of strings
    blockers: str                 # JSON array of strings
    behavior_patterns: str        # JSON array of strings
    knowledge_frontier: str       # JSON array of strings
    brain_tree_layout: str        # JSON: [{name, icon, description, items: [{kind, label, ...}]}]
    graph_health: str             # fragmented | growing | healthy | stale | unknown
    model_version: int
    last_deep_reflection: Optional[str] = None
    updated_at: Optional[str] = None


@strawberry.type
class GoalNodeGQL:
    """A user goal with lifecycle managed by the goal achievement engine."""
    id: str
    user_id: str
    title: str
    raw_statement: str
    status: str         # vague | clarifying | clear | active | achieved | abandoned
    why: str
    success_criteria: str
    deadline: str
    time_per_week: float
    current_level: str
    main_blocker: str
    progress_score: float
    plan_id: str
    pending_question_signal_id: str
    source: str         # manual | behavior | chat
    last_activity: str
    created_at: str
    updated_at: str


@strawberry.type
class LifeAreaGQL:
    """An auto-detected cluster of the user's life, maintained by the organizer agent."""
    id: str
    name: str
    description: str
    confidence: float   # 0.0–1.0
    last_active: Optional[str] = None
    created_at: Optional[str] = None
    node_count: int = 0


# ─── Global search types ─────────────────────────────────────────────────────

@strawberry.type
class SearchResultItemGQL:
    """A single result from the global cross-content search."""
    id: str
    title: str
    snippet: str          # truncated preview of content (~120 chars)
    result_type: str      # "knowledge" | "book" | "note" | "plan" | "chat"
    url: str              # frontend route to push to
    metadata: Optional[str] = None  # JSON: {author, status, type, ...}


# ─── Onboarding preview types ────────────────────────────────────────────────

@strawberry.type
class ProposedPageGQL:
    title: str
    description: str = ""
    icon: str = "📄"

@strawberry.type
class ProposedWorkspaceGQL:
    title: str
    icon: str
    description: str = ""
    pages: list[ProposedPageGQL] = strawberry.field(default_factory=list)

@strawberry.type
class ProposedTaskGQL:
    title: str
    area: str = ""

@strawberry.type
class OnboardingPreviewGQL:
    personality_badges: list[str] = strawberry.field(default_factory=list)
    workspaces: list[ProposedWorkspaceGQL] = strawberry.field(default_factory=list)
    initial_tasks: list[ProposedTaskGQL] = strawberry.field(default_factory=list)
    summary: str = ""


# ─── Workspace organizer types ────────────────────────────────────────────────

@strawberry.type
class WorkspaceSuggestionGQL:
    id: str
    type: str           # "merge" | "move" | "create" | "rename" | "archive"
    title: str
    description: str
    affected_ids: list[str] = strawberry.field(default_factory=list)

@strawberry.type
class WorkspaceOrganizeResultGQL:
    success: bool
    actions_taken: list[str] = strawberry.field(default_factory=list)
    message: str = ""


# ─── Planning Intelligence types ──────────────────────────────────────────────

@strawberry.type
class PlanMilestoneGQL:
    """A milestone extracted from the plan text by the LLM."""
    title: str
    target_date: str = ""
    description: str = ""


@strawberry.type
class PlanVariablesGQL:
    """Structured variables extracted from an ActionPlan's plain text by the LLM.

    Cached on the node and re-extracted when the text hash changes or the
    cache is older than ``plan_detail.CACHE_TTL_HOURS``.
    """
    deadline: str = ""
    weekly_hours: Optional[float] = None
    total_hours_estimated: Optional[float] = None
    milestones: list[PlanMilestoneGQL] = strawberry.field(default_factory=list)
    blockers: list[str] = strawberry.field(default_factory=list)
    success_criteria: list[str] = strawberry.field(default_factory=list)
    key_concepts: list[str] = strawberry.field(default_factory=list)


@strawberry.type
class ActionPlanDetailGQL:
    """Full detail view of an ActionPlan: plain-text rendering + extracted variables."""
    id: str
    title: str
    status: str = ""
    goal_id: str = ""
    plain_text: str = ""
    text_hash: str = ""
    variables: PlanVariablesGQL = strawberry.field(default_factory=PlanVariablesGQL)
    extracted_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@strawberry.type
class PlanHealthGQL:
    """Health snapshot for an ActionPlan — computed deterministically from task data."""
    plan_id: str
    user_id: str
    score: float                      # 0-100
    status: str                       # on_track | at_risk | derailing | abandoned
    total_tasks: int
    done_tasks: int
    in_progress_tasks: int
    completion_pct: float             # 0-100
    days_remaining: Optional[int] = None
    projected_completion: Optional[str] = None   # ISO date
    days_since_activity: int = 0
    risk_factors: list[str] = strawberry.field(default_factory=list)
    recommendation: str = ""
    updated_at: Optional[str] = None




@strawberry.type
class ScheduledEventGQL:
    """A time-based event the agent (or user) put on the calendar.

    Stored as :AgentAction with type='scheduled_event' under the hood; this
    GQL type exposes the calendar-shaped projection so the frontend doesn't
    have to dig into the action payload.
    """
    id: str
    user_id: str
    kind: str                    # study_session | review_session | focus_block | reminder | check_in
    title: str
    description: str
    scheduled_at: str            # ISO datetime when the notification fires
    duration_minutes: Optional[int] = None
    reminder_minutes_before: Optional[int] = None
    status: str                  # pending | delivered | responded | cancelled
    created_by: str              # agent | user
    related_target_id: Optional[str] = None
    snoozed_count: int = 0
    channels: list[str] = strawberry.field(default_factory=list)   # push | whatsapp | email
    delivered_via: str = "{}"    # JSON: {channel: {sent_at, success, error?}}
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    delivered_at: Optional[str] = None


@strawberry.type
class LearningScheduleResultGQL:
    """Summary of `generate_learning_schedule` — what got placed on the calendar."""
    goal_id: str
    plan_id: str
    blocks_created: int
    check_ins_created: int
    cancelled_previous: int
    first_block_at: Optional[str] = None
    last_block_at: Optional[str] = None
    events: list[ScheduledEventGQL] = strawberry.field(default_factory=list)
