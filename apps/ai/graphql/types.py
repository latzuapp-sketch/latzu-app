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

    related_node_ids: str = "[]"     # JSON array
    user_response: Optional[str] = None
    responded_at: Optional[str] = None
    was_effective: Optional[bool] = None

    created_at: str
    updated_at: str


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
