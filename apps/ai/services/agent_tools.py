"""Agent tool definitions and executor for Latzu AI.

Tools available to the AI agent:
  - create_task             — create a single PlanningTask (EntityInstance)
  - create_multiple_tasks   — bulk-create tasks in one call
  - list_tasks              — read user's tasks from Neo4j
  - update_task             — update task properties (status, priority, etc.)
  - create_knowledge_node   — add a KnowledgeNode to the graph
  - search_knowledge        — vector-search the knowledge base
"""

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from google.genai import types

from apps.ai.services.embeddings import vector_search
from apps.ai.services.tracing import traceable
from core.db import run_query, run_write

logger = logging.getLogger(__name__)

# ─── Constants ────────────────────────────────────────────────────────────────

_PHASE_COLOR_CYCLE = ["indigo", "violet", "teal", "emerald", "amber", "rose", "sky", "orange"]

# ─── Helpers ──────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(UTC).isoformat()


def _parse_props(raw: Any) -> dict:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return raw or {}


def _optional_list(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    items = [str(item).strip() for item in value if str(item).strip()]
    return items or None


def _task_tracking_props(args: dict, *, default_source: str = "ai") -> dict[str, Any]:
    """Map snake_case tool inputs to PlanningTask tracking properties."""
    mapping = {
        "due_date": "dueDate",
        "due_time": "dueTime",
        "phase_index": "phaseIndex",
        "sub_phase_id": "subPhaseId",
        "plan_id": "planId",
        "project_id": "projectId",
        "board_id": "boardId",
        "list_id": "listId",
        "issue_key": "issueKey",
        "assignee_user_id": "assigneeUserId",
        "assignee_name": "assigneeName",
        "estimate_minutes": "estimateMinutes",
        "spent_minutes": "spentMinutes",
        "parent_task_id": "parentTaskId",
        "acceptance_criteria": "acceptanceCriteria",
        "created_by": "createdBy",
    }
    props: dict[str, Any] = {
        "source": args.get("source") or default_source,
        "createdBy": args.get("created_by") or ("ai" if default_source == "ai" else "system"),
    }
    for input_key, prop_key in mapping.items():
        if input_key in args:
            props[prop_key] = args.get(input_key)
    for key in ("labels", "blocked_by"):
        values = _optional_list(args.get(key))
        if values is not None:
            props["blockedBy" if key == "blocked_by" else key] = values
    if "rank" in args:
        props["rank"] = args.get("rank")
    if "category" in args:
        props["category"] = args.get("category")
    return props


# ─── Shared tool schemas (provider-agnostic) ──────────────────────────────────

_TOOL_SCHEMAS: list[dict] = [
    {
        "name": "create_plan",
        "description": (
            "Create an action plan (non-study) for the user — projects, goals, initiatives. "
            "For study plans with learning phases, use create_study_plan instead. "
            "Call AFTER gathering: title, goal, deadline, whether to auto-generate tasks."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short descriptive plan title"},
                "goal": {"type": "string", "description": "The main objective or outcome the user wants to achieve"},
                "type": {"type": "string", "description": "Plan type: 'study' or 'action'"},
                "description": {"type": "string", "description": "Optional additional context or notes about the plan"},
                "due_date": {"type": "string", "description": "Optional deadline in YYYY-MM-DD format"},
            },
            "required": ["title", "goal", "type"],
        },
    },
    {
        "name": "create_study_plan",
        "description": (
            "Create a comprehensive study plan with learning phases, schedule, and tasks. "
            "Call this IMMEDIATELY when the user wants to learn something — do NOT wait for more info. "
            "Use sensible defaults for any missing fields: beginner level, 3 days/week (Mon-Wed-Fri), "
            "1h/day, afternoon, 3-month duration. "
            "Creates the plan, all scheduled tasks with content types, and a rich learning roadmap."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Study plan title (e.g. 'Plan de Estudio: Python desde cero')"},
                "goal": {"type": "string", "description": "The main learning objective"},
                "due_date": {"type": "string", "description": "Target completion date in YYYY-MM-DD format (optional)"},
                "schedule": {
                    "type": "object",
                    "description": "The user's study schedule",
                    "properties": {
                        "days_per_week": {"type": "integer", "description": "Number of study days per week"},
                        "hours_per_day": {"type": "number", "description": "Study hours per day"},
                        "preferred_days": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "List of preferred study days in Spanish (e.g. ['Lunes', 'Miércoles', 'Viernes'])",
                        },
                        "preferred_time": {
                            "type": "string",
                            "description": "Preferred study time: 'mañana' | 'tarde' | 'noche'",
                        },
                    },
                    "required": ["days_per_week", "hours_per_day"],
                },
                "phases": {
                    "type": "array",
                    "description": "Ordered list of learning phases/stages. Each phase can have sub-phases for finer granularity.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "description": "Unique phase ID (e.g. 'ph-0', 'ph-1'). Required — used by sub-phase references."},
                            "title": {"type": "string", "description": "Phase title (e.g. 'Fundamentos', 'Intermedio', 'Proyecto Final')"},
                            "description": {"type": "string", "description": "Brief description of what this phase covers"},
                            "duration_weeks": {"type": "integer", "description": "Estimated duration in weeks"},
                            "color": {"type": "string", "description": "Phase accent color: indigo | violet | teal | emerald | amber | rose | sky | orange"},
                            "topics": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "List of specific topics covered in this phase",
                            },
                            "sub_phases": {
                                "type": "array",
                                "description": "Optional sub-phases to break the phase into smaller chunks",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "id": {"type": "string", "description": "Unique sub-phase ID (e.g. 'sp-0-0'). Required — tasks reference this."},
                                        "title": {"type": "string", "description": "Sub-phase title (e.g. 'Variables y tipos', 'Funciones básicas')"},
                                        "topics": {
                                            "type": "array",
                                            "items": {"type": "string"},
                                            "description": "Topics covered in this sub-phase",
                                        },
                                    },
                                    "required": ["id", "title"],
                                },
                            },
                        },
                        "required": ["id", "title", "duration_weeks", "topics"],
                    },
                },
                "tasks": {
                    "type": "array",
                    "description": "Individual study tasks with specific dates and content types",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string", "description": "Task title"},
                            "description": {"type": "string", "description": "Brief task description"},
                            "due_date": {"type": "string", "description": "Due date YYYY-MM-DD (use real upcoming dates based on today's date and the user's preferred study days)"},
                            "due_time": {"type": "string", "description": "Due time HH:MM in 24h format based on preferred_time (mañana=09:00, tarde=15:00, noche=20:00)"},
                            "content_type": {
                                "type": "string",
                                "description": "Content type: lesson | reading | flashcard | quiz | video | practice | task",
                            },
                            "content_ref": {"type": "string", "description": "Optional reference URL or content identifier"},
                            "phase_index": {"type": "integer", "description": "0-based index of the phase this task belongs to"},
                            "sub_phase_id": {"type": "string", "description": "Optional ID of the sub-phase within the phase (must match a sub_phases[].id from the phases array)"},
                            "priority": {"type": "string", "description": "low | medium | high"},
                        },
                        "required": ["title", "due_date", "content_type", "phase_index"],
                    },
                },
            },
            "required": ["title", "goal", "schedule", "phases"],
        },
    },
    {
        "name": "create_task",
        "description": (
            "Create a single planning task for the user. "
            "Use this to add a new to-do, reminder, or lesson to the user's plan."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Task title (required)"},
                "description": {"type": "string", "description": "Optional task description or notes"},
                "priority": {"type": "string", "description": "Priority level: low | medium | high (default: medium)"},
                "due_date": {"type": "string", "description": "Due date in YYYY-MM-DD format (optional)"},
                "category": {"type": "string", "description": "Category: task | lesson | reminder (default: task)"},
                "due_time": {"type": "string", "description": "Due time in HH:MM format (optional, 24h)"},
                "plan_id": {"type": "string", "description": "Optional plan ID to link this task to an action plan"},
                "project_id": {"type": "string", "description": "Project ID for Jira/Trello-style boards"},
                "board_id": {"type": "string", "description": "Board ID for Jira/Trello-style boards"},
                "list_id": {"type": "string", "description": "Board list/column ID"},
                "issue_key": {"type": "string", "description": "Human-readable issue key, e.g. LAT-24"},
                "phase_index": {"type": "integer", "description": "0-based index of the plan phase this task belongs to (when plan has phases)"},
                "source": {"type": "string", "description": "manual | ai | plan | calendar | system (default: ai)"},
                "labels": {"type": "array", "items": {"type": "string"}, "description": "Tracking labels/tags for the task"},
                "assignee_user_id": {"type": "string", "description": "Optional owner/responsible user ID"},
                "assignee_name": {"type": "string", "description": "Optional owner/responsible display name"},
                "estimate_minutes": {"type": "integer", "description": "Estimated effort in minutes"},
                "spent_minutes": {"type": "integer", "description": "Tracked effort in minutes"},
                "rank": {"type": "number", "description": "Sort order within a board column"},
                "parent_task_id": {"type": "string", "description": "Parent task ID when creating a subtask"},
                "blocked_by": {"type": "array", "items": {"type": "string"}, "description": "Task IDs blocking this task"},
                "acceptance_criteria": {"type": "string", "description": "Definition of done / acceptance criteria"},
                "created_by": {"type": "string", "description": "user | ai | system (default: ai)"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "create_multiple_tasks",
        "description": (
            "Create multiple planning tasks at once. "
            "Use this when the user asks for a study plan, task list, or several tasks together."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "description": "Array of tasks to create",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "description": {"type": "string"},
                            "priority": {"type": "string", "description": "low | medium | high"},
                            "due_date": {"type": "string", "description": "YYYY-MM-DD"},
                            "category": {"type": "string", "description": "task | lesson | reminder"},
                            "due_time": {"type": "string", "description": "HH:MM (optional)"},
                            "plan_id": {"type": "string", "description": "Optional plan ID to link to an action plan"},
                            "project_id": {"type": "string"},
                            "board_id": {"type": "string"},
                            "list_id": {"type": "string"},
                            "issue_key": {"type": "string"},
                            "phase_index": {"type": "integer", "description": "0-based index of the plan phase this task belongs to (required when plan has phases)"},
                            "source": {"type": "string", "description": "manual | ai | plan | calendar | system"},
                            "labels": {"type": "array", "items": {"type": "string"}},
                            "assignee_user_id": {"type": "string"},
                            "assignee_name": {"type": "string"},
                            "estimate_minutes": {"type": "integer"},
                            "spent_minutes": {"type": "integer"},
                            "rank": {"type": "number"},
                            "parent_task_id": {"type": "string"},
                            "blocked_by": {"type": "array", "items": {"type": "string"}},
                            "acceptance_criteria": {"type": "string"},
                            "created_by": {"type": "string", "description": "user | ai | system"},
                        },
                        "required": ["title"],
                    },
                },
            },
            "required": ["tasks"],
        },
    },
    {
        "name": "list_tasks",
        "description": "List the user's existing planning tasks.",
        "parameters": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "Filter by status: todo | in_progress | done (optional, returns all if omitted)"},
                "label": {"type": "string", "description": "Filter by label/tag"},
                "plan_id": {"type": "string", "description": "Filter by parent plan ID"},
                "project_id": {"type": "string", "description": "Filter by project ID"},
                "board_id": {"type": "string", "description": "Filter by board ID"},
                "list_id": {"type": "string", "description": "Filter by list/column ID"},
                "blocked": {"type": "boolean", "description": "When true, return tasks with blockers"},
                "overdue": {"type": "boolean", "description": "When true, return overdue unfinished tasks"},
                "limit": {"type": "integer", "description": "Max number of tasks to return (default: 20)"},
            },
        },
    },
    {
        "name": "update_task",
        "description": "Update an existing task's status, priority, title, or description.",
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "The ID of the task to update"},
                "status": {"type": "string", "description": "New status: todo | in_progress | done"},
                "priority": {"type": "string", "description": "New priority: low | medium | high"},
                "title": {"type": "string", "description": "New title for the task"},
                "description": {"type": "string", "description": "New description for the task"},
                "due_date": {"type": "string", "description": "New due date in YYYY-MM-DD format"},
                "due_time": {"type": "string", "description": "New due time in HH:MM format"},
                "category": {"type": "string", "description": "New category"},
                "project_id": {"type": "string", "description": "Project ID"},
                "board_id": {"type": "string", "description": "Board ID"},
                "list_id": {"type": "string", "description": "List/column ID"},
                "issue_key": {"type": "string", "description": "Issue key"},
                "labels": {"type": "array", "items": {"type": "string"}, "description": "Replace labels/tags"},
                "assignee_user_id": {"type": "string", "description": "Responsible user ID"},
                "assignee_name": {"type": "string", "description": "Responsible display name"},
                "estimate_minutes": {"type": "integer", "description": "Estimated effort in minutes"},
                "spent_minutes": {"type": "integer", "description": "Tracked effort in minutes"},
                "rank": {"type": "number", "description": "Sort order within a board column"},
                "parent_task_id": {"type": "string", "description": "Parent task ID"},
                "blocked_by": {"type": "array", "items": {"type": "string"}, "description": "Blocking task IDs"},
                "acceptance_criteria": {"type": "string", "description": "Definition of done / acceptance criteria"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "split_task",
        "description": "Split a large task into smaller subtasks linked by parent_task_id.",
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Parent task ID"},
                "subtasks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "description": {"type": "string"},
                            "estimate_minutes": {"type": "integer"},
                            "labels": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["title"],
                    },
                },
            },
            "required": ["task_id", "subtasks"],
        },
    },
    {
        "name": "create_project",
        "description": "Create a Jira/Trello-style project.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "key": {"type": "string", "description": "Short project key, e.g. LAT"},
                "description": {"type": "string"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "create_board",
        "description": "Create a board inside a project.",
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "name": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["project_id", "name"],
        },
    },
    {
        "name": "create_board_list",
        "description": "Create a dynamic board list/column.",
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "board_id": {"type": "string"},
                "name": {"type": "string"},
                "description": {"type": "string"},
                "order": {"type": "number"},
                "maps_to_task_status": {"type": "string", "description": "todo | in_progress | done"},
            },
            "required": ["project_id", "board_id", "name"],
        },
    },
    {
        "name": "move_task",
        "description": "Move a task to another board list/column.",
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "list_id": {"type": "string"},
                "status": {"type": "string", "description": "todo | in_progress | done"},
                "rank": {"type": "number"},
            },
            "required": ["task_id", "list_id"],
        },
    },
    {
        "name": "comment_task",
        "description": "Add a comment to a task.",
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "body": {"type": "string"},
                "project_id": {"type": "string"},
                "board_id": {"type": "string"},
            },
            "required": ["task_id", "body"],
        },
    },
    {
        "name": "link_tasks",
        "description": "Create a relationship between two tasks.",
        "parameters": {
            "type": "object",
            "properties": {
                "from_task_id": {"type": "string"},
                "to_task_id": {"type": "string"},
                "relationship_type": {"type": "string", "description": "BLOCKS | RELATES_TO | DUPLICATES | PARENT_OF"},
            },
            "required": ["from_task_id", "to_task_id", "relationship_type"],
        },
    },
    {
        "name": "watch_task",
        "description": "Add or remove the current user as a watcher of a task.",
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "watching": {"type": "boolean"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "summarize_project_status",
        "description": "Summarize task status counts for a project or board.",
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "board_id": {"type": "string"},
            },
        },
    },
    {
        "name": "prioritize_board",
        "description": "Rank unfinished tasks within a board.",
        "parameters": {
            "type": "object",
            "properties": {
                "board_id": {"type": "string"},
                "limit": {"type": "integer"},
            },
            "required": ["board_id"],
        },
    },
    {
        "name": "prioritize_backlog",
        "description": "Re-rank unfinished tasks by priority, due date, and blockers.",
        "parameters": {
            "type": "object",
            "properties": {
                "plan_id": {"type": "string", "description": "Optional plan ID to prioritize within"},
                "limit": {"type": "integer", "description": "Max tasks to reprioritize (default: 50)"},
            },
        },
    },
    {
        "name": "detect_blocked_tasks",
        "description": "Return tasks that have blockers or mention blocked/waiting in their content.",
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Max blocked tasks to return (default: 20)"},
            },
        },
    },
    {
        "name": "suggest_next_task",
        "description": "Suggest the next best task to work on from the user's unfinished tasks.",
        "parameters": {
            "type": "object",
            "properties": {
                "plan_id": {"type": "string", "description": "Optional plan ID to suggest within"},
            },
        },
    },
    {
        "name": "create_knowledge_node",
        "description": "Create a new knowledge node in the user's personal knowledge base.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Node name or title"},
                "content": {"type": "string", "description": "Node content or explanation"},
                "node_type": {"type": "string", "description": "Type: concept | fact | person | place | event | other (default: concept)"},
            },
            "required": ["name", "content"],
        },
    },
    {
        "name": "search_knowledge",
        "description": "Search the user's knowledge base for relevant information.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "limit": {"type": "integer", "description": "Max results (default: 5)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "create_flashcard_deck",
        "description": (
            "Create a flashcard deck with cards for the user. "
            "Use this when the user asks to create flashcards, study cards, or memorization material for a topic. "
            "Provide a deck name and a list of question-answer pairs — the AI should generate the Q&A content."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "deck_name": {"type": "string", "description": "Name of the deck (e.g. 'Integrales Indefinidas', 'Vocabulario Inglés')"},
                "description": {"type": "string", "description": "Brief description of what the deck covers"},
                "color": {"type": "string", "description": "Deck color: teal | purple | blue | green | orange | red (default: teal)"},
                "cards": {
                    "type": "array",
                    "description": "List of flashcard question-answer pairs",
                    "items": {
                        "type": "object",
                        "properties": {
                            "front": {"type": "string", "description": "Question or concept on the front of the card"},
                            "back": {"type": "string", "description": "Answer or explanation on the back of the card"},
                        },
                        "required": ["front", "back"],
                    },
                },
            },
            "required": ["deck_name", "cards"],
        },
    },
    {
        "name": "get_learning_progress",
        "description": (
            "Get the user's real learning progress and stats from the database. "
            "Use this when the user asks about their progress, what they've done, how they're doing, "
            "or when you need context to give personalized advice. "
            "Returns tasks completed, pending flashcards, active plans, and knowledge nodes."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "get_due_flashcards",
        "description": (
            "Get the flashcards the user needs to review today according to the spaced repetition schedule (SM-2). "
            "Use this when the user asks what to study, what's due, or wants to start a review session. "
            "Returns the cards grouped by deck with front/back content."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Max number of cards to return (default: 15)"},
            },
        },
    },
    {
        "name": "create_workspace",
        "description": (
            "Create a new workspace for the user. "
            "A workspace is a top-level container (like a subject, project, or topic area). "
            "Returns the workspace ID needed to add pages to it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Workspace title (e.g. '📚 Materias', '🎯 Metas')"},
                "description": {"type": "string", "description": "Brief description of what this workspace is for"},
                "icon": {"type": "string", "description": "Emoji icon for the workspace (e.g. '📚', '🎯', '📝', '💡')"},
            },
            "required": ["title", "icon"],
        },
    },
    # ── Study agent tools ──────────────────────────────────────────────────────
    {
        "name": "record_study_outcome",
        "description": (
            "Record the result of a completed study session for a specific task. "
            "Use this after a student completes a quiz, flashcard session, reading, or practice exercise. "
            "Provide the task_id and the relevant outcome data."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "ID of the task that was studied"},
                "outcome_type": {"type": "string", "description": "Type: quiz | flashcard | reading | practice"},
                "score_correct": {"type": "integer", "description": "Number of correct answers (quiz only)"},
                "score_total": {"type": "integer", "description": "Total number of questions (quiz only)"},
                "cards_reviewed": {"type": "integer", "description": "Number of flashcards reviewed (flashcard only)"},
                "duration_minutes": {"type": "number", "description": "Time spent in minutes"},
                "notes": {"type": "string", "description": "Optional qualitative notes from the session"},
            },
            "required": ["task_id", "outcome_type"],
        },
    },
    {
        "name": "get_plan_details",
        "description": (
            "Get the full details of a study plan: its phases, tasks with status, "
            "and performance outcomes. Use this to understand progress before adapting a plan."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "plan_id": {"type": "string", "description": "ID of the study plan to inspect"},
            },
            "required": ["plan_id"],
        },
    },
    {
        "name": "adapt_plan_tasks",
        "description": (
            "Adapt a study plan based on the student's actual performance. "
            "Can: reschedule overdue tasks, add extra review tasks for weak areas, "
            "mark irrelevant tasks as skipped, or adjust task priority. "
            "Call this after analyzing performance data."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "plan_id": {"type": "string", "description": "ID of the plan to adapt"},
                "actions": {
                    "type": "array",
                    "description": "List of adaptation actions",
                    "items": {
                        "type": "object",
                        "properties": {
                            "action": {"type": "string", "description": "reschedule | add_review | skip | reprioritize"},
                            "task_id": {"type": "string", "description": "Task to act on (for reschedule/skip/reprioritize)"},
                            "new_due_date": {"type": "string", "description": "New due date YYYY-MM-DD (for reschedule)"},
                            "new_priority": {"type": "string", "description": "New priority: low|medium|high (for reprioritize)"},
                            "review_title": {"type": "string", "description": "Title for new review task (for add_review)"},
                            "review_due_date": {"type": "string", "description": "Due date for new review task YYYY-MM-DD"},
                            "review_content_type": {"type": "string", "description": "Content type for review task: quiz|flashcard|reading|practice"},
                        },
                        "required": ["action"],
                    },
                },
                "reason": {"type": "string", "description": "Explanation of why the plan is being adapted"},
            },
            "required": ["plan_id", "actions", "reason"],
        },
    },
    {
        "name": "get_study_predictions",
        "description": (
            "Predict the student's next best actions and estimated plan completion. "
            "Returns: what to study next, predicted completion date, areas at risk of falling behind, "
            "and optimal study schedule adjustments. Use this to give proactive advice."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "plan_id": {"type": "string", "description": "Optional — focus predictions on a specific plan"},
            },
        },
    },
    {
        "name": "generate_proactive_insight",
        "description": (
            "Generate and save a proactive notification/insight for the student. "
            "Use this when you detect something worth flagging: falling behind, great progress, "
            "upcoming deadline, a topic they should review before moving on."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "The insight message (under 130 chars, in Spanish)"},
                "insight_type": {"type": "string", "description": "Type: insight | reminder | achievement | prediction | adapt"},
            },
            "required": ["message", "insight_type"],
        },
    },
    {
        "name": "generate_task_content",
        "description": (
            "Generate quiz questions, a flashcard deck, or a lesson for a specific task — "
            "SEPARATE from the task metadata. "
            "Call this for the FIRST task immediately after create_study_plan. "
            "Do NOT call it for all tasks at once; subsequent tasks get content generated "
            "automatically in the background after each previous task is completed. "
            "You may also call it explicitly when the student asks to regenerate content "
            "or when you want to adapt content based on recent performance."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "The ID of the task to generate content for"},
                "adaptation_notes": {
                    "type": "string",
                    "description": (
                        "Optional guidance to shape the content based on previous performance. "
                        "E.g. 'Student scored 40% on previous quiz — reinforce basics, more examples'. "
                        "Leave empty for the first task or when there is no prior performance data."
                    ),
                },
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "create_workspace_page",
        "description": (
            "Create a page inside an existing workspace. "
            "Pages can represent subjects, topics, notes, goals, or any structured content. "
            "Use workspace_id from a previous create_workspace call."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "workspace_id": {"type": "string", "description": "ID of the workspace (from create_workspace result)"},
                "title": {"type": "string", "description": "Page title"},
                "page_type": {"type": "string", "description": "Page type: 'page' (default) or 'note'"},
                "content": {"type": "string", "description": "Initial markdown content for the page (optional)"},
                "parent_id": {"type": "string", "description": "Parent page ID for nested pages (optional)"},
            },
            "required": ["workspace_id", "title"],
        },
    },
    {
        "name": "schedule_event",
        "description": (
            "Put a future event on the user's calendar so they get a notification at that time. "
            "Use this whenever you commit the user to a study session, a review, a focus block, "
            "or a follow-up check-in. The user gets a push notification at the scheduled time "
            "with options: Empezar / +15 min / Saltar. "
            "ALWAYS prefer this over a passive 'reminder' — schedule the actual block of time."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "description": (
                        "Event kind: 'study_session' (timed study on a topic), "
                        "'review_session' (SRS review of due cards), 'focus_block' (deep work), "
                        "'reminder' (single ping, no duration), 'check_in' (agent asks how a goal is going)."
                    ),
                },
                "title": {
                    "type": "string",
                    "description": "Short title shown in the notification (≤80 chars). E.g. 'Estudia OSPF'.",
                },
                "description": {
                    "type": "string",
                    "description": "Optional one-sentence context for the user when the notification fires.",
                },
                "when_iso": {
                    "type": "string",
                    "description": (
                        "Absolute ISO8601 datetime when the event fires (e.g. '2026-05-03T19:00:00-05:00'). "
                        "Must be in the future. If the user said something relative like 'mañana 7pm', "
                        "convert it to an absolute timestamp before calling."
                    ),
                },
                "duration_minutes": {
                    "type": "integer",
                    "description": "How long the session should last (default 25 = one Pomodoro). Ignored for 'reminder'.",
                },
                "reminder_minutes_before": {
                    "type": "integer",
                    "description": "Optional pre-notification N minutes before. Use sparingly.",
                },
                "related_target_id": {
                    "type": "string",
                    "description": "Optional ID of a plan, task, goal, or knowledge node this event relates to.",
                },
                "channels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "ACTIVE notification channels — pushed to the user outside the app. "
                        "Every event is ALWAYS visible in the in-app bell when the user opens Latzu, "
                        "regardless of channels (that surface is automatic). Use channels to also "
                        "reach the user when they DON'T have the app open. Options: "
                        "'whatsapp' = pushed to the user's phone (best for time-sensitive things "
                        "they'd miss otherwise). 'email' = sent to their inbox (best for non-urgent "
                        "reminders + summaries). "
                        "Default: [] = in-app only, no active push. "
                        "Examples: a study session in 20 min while they're using the app → []; "
                        "a study session at 7am tomorrow → ['whatsapp']; "
                        "a weekly check-in → ['email']."
                    ),
                },
            },
            "required": ["kind", "title", "when_iso"],
        },
    },
    {
        "name": "list_upcoming_events",
        "description": (
            "List events the agent has already scheduled for the user (or that the user scheduled themselves). "
            "Use this BEFORE scheduling a new event to avoid double-booking the same slot."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "days_ahead": {
                    "type": "integer",
                    "description": "How many days into the future to look (default 7).",
                },
            },
            "required": [],
        },
    },
    {
        "name": "cancel_event",
        "description": "Cancel a previously scheduled event. Use this when the user explicitly asks to cancel.",
        "parameters": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "ID returned from schedule_event."},
            },
            "required": ["event_id"],
        },
    },

    # ── Mentor tools (used by chat scope=mentor + reflection cycles) ─────────
    {
        "name": "regenerate_next_tasks",
        "description": (
            "Generate the next N adaptive tasks for an active plan. The mentor "
            "should call this when the user reports completing tasks and the "
            "plan is running low (≤2 pending), or when the user asks 'qué hago "
            "ahora'. Reads recent completions + outcomes and adapts difficulty."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "plan_id": {"type": "string", "description": "Plan id (uuid) to extend."},
                "n": {"type": "integer", "description": "How many tasks to generate. Default 3, max 5."},
            },
            "required": ["plan_id"],
        },
    },
    {
        "name": "detect_or_create_goal",
        "description": (
            "Register a new goal the user just stated. The clarification cycle "
            "(6 questions) is handled automatically by the reflection loop — "
            "your only job here is to capture the raw intent so it enters the "
            "system. Don't call if the goal already exists."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "raw_statement": {
                    "type": "string",
                    "description": "User's exact phrasing of the goal (e.g. 'quiero aprender guitarra').",
                },
                "title": {
                    "type": "string",
                    "description": "Short normalized title (e.g. 'Aprender guitarra'). Optional — derived from raw_statement if omitted.",
                },
            },
            "required": ["raw_statement"],
        },
    },
    {
        "name": "update_goal_field",
        "description": (
            "Update a single field on a GoalNode the mentor already knows about. "
            "Used to record progress markers, blockers, or status changes the "
            "user reports in chat. Allowed fields: main_blocker, current_level, "
            "deadline, time_per_week, status, why."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string", "description": "Goal id (uuid)."},
                "field": {
                    "type": "string",
                    "description": "One of: main_blocker, current_level, deadline, time_per_week, status, why.",
                },
                "value": {"type": "string", "description": "New value (free text)."},
            },
            "required": ["goal_id", "field", "value"],
        },
    },
    {
        "name": "mark_goal_blocker",
        "description": (
            "Convenience: record what's blocking the user on a specific goal. "
            "Equivalent to update_goal_field(field='main_blocker'). Use when "
            "the user reports they're stuck on something."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal_id": {"type": "string", "description": "Goal id (uuid)."},
                "blocker_text": {"type": "string", "description": "What's blocking the user, in their own words."},
            },
            "required": ["goal_id", "blocker_text"],
        },
    },
]


def _build_study_plan_blocks(goal: str, schedule: dict, phases: list[dict]) -> str:
    """Generate a rich Block[] JSON string as the study plan description/roadmap."""
    blocks: list[dict] = []

    def blk(btype: str, content: str, **extra) -> dict:
        b: dict = {"id": str(uuid.uuid4())[:8], "type": btype, "content": content}
        b.update(extra)
        return b

    # Goal callout
    blocks.append(blk("callout", f"**Objetivo:** {goal}", icon="🎯"))

    # Schedule section
    blocks.append(blk("heading_2", "📅 Cronograma de Estudio"))
    days = schedule.get("preferred_days") or []
    days_str = ", ".join(days) if days else f"{schedule.get('days_per_week', 3)} días a la semana"
    blocks.append(blk("bulleted_list", f"**Días de estudio:** {days_str}"))
    hours = schedule.get("hours_per_day", 1)
    blocks.append(blk("bulleted_list", f"**Horas por día:** {hours} hora(s)"))
    time_pref = schedule.get("preferred_time", "")
    if time_pref:
        blocks.append(blk("bulleted_list", f"**Horario preferido:** {time_pref}"))
    total_weeks = sum(int(p.get("duration_weeks", 1)) for p in phases)
    blocks.append(blk("bulleted_list", f"**Duración total estimada:** ~{total_weeks} semana(s)"))

    # Learning map
    blocks.append(blk("heading_2", "🗺️ Mapa de Aprendizaje"))
    for i, phase in enumerate(phases, 1):
        dur = phase.get("duration_weeks", 1)
        ptitle = phase.get("title", f"Fase {i}")
        blocks.append(blk("heading_3", f"Fase {i}: {ptitle} ({dur} semana(s))"))
        desc = (phase.get("description") or "").strip()
        if desc:
            blocks.append(blk("paragraph", desc))
        for topic in phase.get("topics") or []:
            blocks.append(blk("bulleted_list", str(topic)))

    # Progress notes section
    blocks.append(blk("heading_2", "📊 Notas de Progreso"))
    blocks.append(blk("paragraph", ""))

    return json.dumps(blocks)


_STUDY_AGENT_TOOL_NAMES = {
    "record_study_outcome", "get_plan_details", "adapt_plan_tasks",
    "get_study_predictions", "generate_proactive_insight",
    "generate_task_content",
    # shared with main agent:
    "get_learning_progress", "get_due_flashcards", "list_tasks",
    "create_plan", "create_study_plan",
    "create_task", "create_multiple_tasks", "update_task",
    "split_task", "prioritize_backlog", "detect_blocked_tasks", "suggest_next_task",
    "create_project", "create_board", "create_board_list",
    "move_task", "comment_task", "link_tasks", "watch_task",
    "summarize_project_status", "prioritize_board",
    # scheduling — study scope is the primary user
    "schedule_event", "list_upcoming_events", "cancel_event",
}


def get_agent_tools() -> list:
    """Return Gemini-format tool declarations for the main agent."""
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name=schema["name"],
                    description=schema["description"],
                    parameters=schema["parameters"],
                )
                for schema in _TOOL_SCHEMAS
            ]
        )
    ]


def get_study_agent_tools() -> list:
    """Return Gemini-format tool declarations for the study plan agent (subset + study tools)."""
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name=schema["name"],
                    description=schema["description"],
                    parameters=schema["parameters"],
                )
                for schema in _TOOL_SCHEMAS
                if schema["name"] in _STUDY_AGENT_TOOL_NAMES
            ]
        )
    ]


def get_agent_tools_openai() -> list[dict]:
    """Return OpenAI-format tool declarations for the main agent."""
    return [
        {"type": "function", "function": schema}
        for schema in _TOOL_SCHEMAS
    ]


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _split_first_week_tasks(
    tasks: list[dict],
    days_per_week: int = 5,
) -> tuple[list[dict], list[dict]]:
    """Return (first_week_tasks, remaining_tasks).

    First-week tasks are those whose due_date falls within 7 days of today.
    If tasks have no due_dates, falls back to the first `days_per_week` tasks.
    """
    if not tasks:
        return [], []

    today = datetime.now(UTC).date()
    cutoff = today + timedelta(days=7)

    dated = [t for t in tasks if t.get("due_date")]
    undated = [t for t in tasks if not t.get("due_date")]

    if dated:
        first_week = [t for t in dated if t["due_date"] <= cutoff.isoformat()]
        rest = [t for t in dated if t["due_date"] > cutoff.isoformat()] + undated
        # Guarantee at least one task
        if not first_week and dated:
            first_week = [dated[0]]
            rest = dated[1:] + undated
        return first_week, rest

    # No due_dates — take first N tasks by days_per_week
    n = max(1, days_per_week)
    return tasks[:n], tasks[n:]


# ─── Tool executor ────────────────────────────────────────────────────────────

class ToolExecutor:
    """Executes agent tool calls and writes results to Neo4j."""

    def __init__(self, user_id: str | None = None):
        self.user_id = user_id

    @traceable("tool_execute", run_type="tool")
    async def execute(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Dispatch a tool call and return the result dict."""
        logger.info("Agent tool call: %s(%s)", tool_name, list(args.keys()))
        try:
            match tool_name:
                case "create_plan":
                    return await self._create_plan(args)
                case "create_study_plan":
                    return await self._create_study_plan(args)
                case "create_task":
                    return await self._create_task(args)
                case "create_multiple_tasks":
                    return await self._create_multiple_tasks(args)
                case "list_tasks":
                    return await self._list_tasks(args)
                case "update_task":
                    return await self._update_task(args)
                case "create_project":
                    return await self._create_project(args)
                case "create_board":
                    return await self._create_board(args)
                case "create_board_list":
                    return await self._create_board_list(args)
                case "move_task":
                    return await self._move_task(args)
                case "comment_task":
                    return await self._comment_task(args)
                case "link_tasks":
                    return await self._link_tasks(args)
                case "watch_task":
                    return await self._watch_task(args)
                case "summarize_project_status":
                    return await self._summarize_project_status(args)
                case "prioritize_board":
                    return await self._prioritize_board(args)
                case "split_task":
                    return await self._split_task(args)
                case "prioritize_backlog":
                    return await self._prioritize_backlog(args)
                case "detect_blocked_tasks":
                    return await self._detect_blocked_tasks(args)
                case "suggest_next_task":
                    return await self._suggest_next_task(args)
                case "create_knowledge_node":
                    return await self._create_knowledge_node(args)
                case "search_knowledge":
                    return await self._search_knowledge(args)
                case "create_flashcard_deck":
                    return await self._create_flashcard_deck(args)
                case "get_learning_progress":
                    return await self._get_learning_progress(args)
                case "get_due_flashcards":
                    return await self._get_due_flashcards(args)
                case "create_workspace":
                    return await self._create_workspace(args)
                case "create_workspace_page":
                    return await self._create_workspace_page(args)
                case "record_study_outcome":
                    return await self._record_study_outcome(args)
                case "get_plan_details":
                    return await self._get_plan_details(args)
                case "adapt_plan_tasks":
                    return await self._adapt_plan_tasks(args)
                case "get_study_predictions":
                    return await self._get_study_predictions(args)
                case "generate_proactive_insight":
                    return await self._generate_proactive_insight(args)
                case "generate_task_content":
                    return await self._generate_task_content(args)
                case "schedule_event":
                    return await self._schedule_event(args)
                case "list_upcoming_events":
                    return await self._list_upcoming_events(args)
                case "cancel_event":
                    return await self._cancel_event(args)
                case "regenerate_next_tasks":
                    return await self._regenerate_next_tasks(args)
                case "detect_or_create_goal":
                    return await self._detect_or_create_goal(args)
                case "update_goal_field":
                    return await self._update_goal_field(args)
                case "mark_goal_blocker":
                    return await self._mark_goal_blocker(args)
                case _:
                    return {"error": f"Unknown tool: {tool_name}"}
        except Exception as exc:
            logger.warning("Tool '%s' failed: %s", tool_name, exc)
            return {"error": str(exc)}

    # ── Plan tools ─────────────────────────────────────────────────────────────

    async def _create_study_plan(self, args: dict) -> dict:
        goal     = args.get("goal", "")
        title    = args.get("title", "")

        # Guard: check for an existing active study plan with a very similar title
        if self.user_id and title:
            existing = await run_query(
                """
                MATCH (e:EntityInstance:ActionPlan)
                WHERE apoc.convert.fromJsonMap(e.properties).userId = $uid
                  AND apoc.convert.fromJsonMap(e.properties).type = 'study'
                  AND apoc.convert.fromJsonMap(e.properties).status <> 'completed'
                RETURN e.id AS id,
                       apoc.convert.fromJsonMap(e.properties).title AS title
                LIMIT 10
                """,
                {"uid": self.user_id},
            )
            if existing:
                # Simple similarity check: same first 3+ words or title substring match
                def _similar(a: str, b: str) -> bool:
                    a, b = a.lower().strip(), b.lower().strip()
                    if a == b:
                        return True
                    words_a = a.split()[:4]
                    return any(b.startswith(w) or w in b for w in words_a if len(w) > 4)

                for row in existing:
                    if _similar(title, str(row.get("title", ""))):
                        return {
                            "warning": "duplicate_plan",
                            "message": (
                                f"Ya existe un plan activo muy similar: '{row['title']}' (id: {row['id']}). "
                                "Si quieres actualizarlo usa adapt_plan_tasks o get_plan_details. "
                                "Si realmente quieres crear uno nuevo con diferente enfoque, llama de nuevo con confirmed=true."
                            ),
                            "existing_plan_id": row["id"],
                            "existing_plan_title": row["title"],
                        }

        plan_id = str(uuid.uuid4())
        now = _now()
        schedule = args.get("schedule", {})
        phases   = args.get("phases", [])
        tasks_in = args.get("tasks", [])
        due_date = args.get("due_date") or None

        # Normalise phases: ensure every phase and sub-phase has an id
        normalized_phases = []
        for i, ph in enumerate(phases):
            phase_id = ph.get("id") or f"ph-{i}"
            sub_phases = []
            for j, sp in enumerate(ph.get("sub_phases") or ph.get("subPhases") or []):
                sub_phases.append({
                    "id":     sp.get("id") or f"sp-{i}-{j}",
                    "title":  sp.get("title", ""),
                    "topics": sp.get("topics") or [],
                })
            normalized_phases.append({
                "id":            phase_id,
                "title":         ph.get("title", ""),
                "description":   ph.get("description", ""),
                "durationWeeks": ph.get("duration_weeks") or ph.get("durationWeeks") or 1,
                "topics":        ph.get("topics") or [],
                "color":         ph.get("color") or _PHASE_COLOR_CYCLE[i % len(_PHASE_COLOR_CYCLE)],
                "subPhases":     sub_phases,
            })

        description = _build_study_plan_blocks(goal, schedule, normalized_phases)

        plan_props = json.dumps({
            "title":       title,
            "description": description,
            "goal":        goal,
            "type":        "study",
            "status":      "active",
            "dueDate":     due_date,
            "userId":      self.user_id or "",
            "aiGenerated": True,
            "schedule":    json.dumps({
                "daysPerWeek":   schedule.get("days_per_week", 3),
                "hoursPerDay":   schedule.get("hours_per_day", 1),
                "preferredDays": schedule.get("preferred_days", []),
                "preferredTime": schedule.get("preferred_time"),
            }),
            "phases": json.dumps(normalized_phases),
        })

        await run_write(
            "CREATE (e:EntityInstance:ActionPlan {"
            "id: $id, entity_type: 'ActionPlan', "
            "properties: $props, created_at: $now, updated_at: $now"
            "})",
            {"id": plan_id, "props": plan_props, "now": now},
        )

        # Only create first-week tasks now; the rest are stored in the plan and created progressively
        first_week_tasks, pending_tasks = _split_first_week_tasks(
            tasks_in,
            days_per_week=schedule.get("days_per_week", 5),
        )

        task_ids: list[dict] = []
        if first_week_tasks:
            task_params = []
            for td in first_week_tasks:
                task_id = str(uuid.uuid4())
                ctype = td.get("content_type", "task")
                task_props = json.dumps({
                    "title":        td.get("title", ""),
                    "description":  td.get("description", ""),
                    "status":       "todo",
                    "priority":     td.get("priority", "medium"),
                    "dueDate":      td.get("due_date") or None,
                    "dueTime":      td.get("due_time") or None,
                    "category":     ctype,
                    "contentType":  ctype,
                    "contentRef":   td.get("content_ref") or None,
                    "phaseIndex":   td.get("phase_index"),
                    "subPhaseId":   td.get("sub_phase_id") or None,
                    "planId":       plan_id,
                    "lessonRef":    None,
                    "googleEventId": None,
                    "userId":       self.user_id or "",
                })
                task_params.append({"id": task_id, "props": task_props})
                task_ids.append({"id": task_id, "title": td.get("title", ""), "content_type": ctype})
            await run_write(
                "UNWIND $tasks AS t "
                "CREATE (e:EntityInstance:PlanningTask {"
                "id: t.id, entity_type: 'PlanningTask', "
                "properties: t.props, created_at: $now, updated_at: $now"
                "})",
                {"tasks": task_params, "now": now},
            )

        # Store upcoming tasks in plan so they can be created week-by-week later
        if pending_tasks:
            pending_props = json.loads(plan_props)
            pending_props["pendingTasks"] = json.dumps(pending_tasks)
            await run_write(
                "MATCH (e:EntityInstance:ActionPlan {id: $id}) SET e.properties = $props",
                {"id": plan_id, "props": json.dumps(pending_props)},
            )

        logger.info(
            "Agent created study plan %s: %r — %d phases, %d week-1 tasks, %d pending",
            plan_id, title, len(normalized_phases), len(task_ids), len(pending_tasks),
        )
        return {
            "id":            plan_id,
            "title":         title,
            "goal":          goal,
            "type":          "study",
            "status":        "active",
            "phases_count":  len(normalized_phases),
            "tasks_created": len(task_ids),
            "tasks_pending": len(pending_tasks),
            "tasks":         task_ids,
            "created":       True,
        }

    async def _create_plan(self, args: dict) -> dict:
        plan_id = str(uuid.uuid4())
        now = _now()
        plan_type = args.get("type", "study").lower()
        if plan_type not in ("study", "action"):
            plan_type = "study"
        props = json.dumps({
            "title": args.get("title", ""),
            "description": args.get("description", ""),
            "goal": args.get("goal", ""),
            "type": plan_type,
            "status": "active",
            "dueDate": args.get("due_date") or None,
            "userId": self.user_id or "",
            "aiGenerated": True,
        })
        await run_write(
            "CREATE (e:EntityInstance:ActionPlan {"
            "id: $id, entity_type: 'ActionPlan', "
            "properties: $props, created_at: $now, updated_at: $now"
            "})",
            {"id": plan_id, "props": props, "now": now},
        )
        logger.info("Agent created plan %s: %r", plan_id, args.get("title"))
        return {
            "id": plan_id,
            "title": args.get("title", ""),
            "goal": args.get("goal", ""),
            "type": plan_type,
            "status": "active",
            "created": True,
        }

    # ── Task tools ─────────────────────────────────────────────────────────────

    async def _create_task(self, args: dict) -> dict:
        entity_id = str(uuid.uuid4())
        now = _now()
        task_props = {
            "title": args.get("title", ""),
            "description": args.get("description", ""),
            "status": args.get("status", "todo"),
            "priority": args.get("priority", "medium"),
            "dueDate": args.get("due_date") or None,
            "dueTime": args.get("due_time") or None,
            "category": args.get("category", "task"),
            "planId": args.get("plan_id") or None,
            "projectId": args.get("project_id") or None,
            "boardId": args.get("board_id") or None,
            "listId": args.get("list_id") or None,
            "issueKey": args.get("issue_key") or None,
            "phaseIndex": args.get("phase_index") if args.get("phase_index") is not None else None,
            "subPhaseId": args.get("sub_phase_id") or None,
            "lessonRef": None,
            "googleEventId": None,
            "userId": self.user_id or "",
            "rank": args.get("rank") if args.get("rank") is not None else datetime.now(UTC).timestamp(),
            "updatedAt": now,
            **_task_tracking_props(args, default_source="ai"),
        }
        props = json.dumps(task_props)
        # Use same label pattern as Entity API: EntityInstance + PlanningTask labels
        await run_write(
            "CREATE (e:EntityInstance:PlanningTask {"
            "id: $id, entity_type: 'PlanningTask', "
            "properties: $props, created_at: $now, updated_at: $now"
            "})",
            {"id": entity_id, "props": props, "now": now},
        )
        logger.info("Agent created task %s: %r", entity_id, args.get("title"))
        return {
            "id": entity_id,
            "title": args.get("title", ""),
            "status": task_props.get("status", "todo"),
            "priority": args.get("priority", "medium"),
            "category": args.get("category", "task"),
            "labels": task_props.get("labels", []),
            "source": task_props.get("source", "ai"),
            "created": True,
        }

    async def _create_multiple_tasks(self, args: dict) -> dict:
        tasks_input = args.get("tasks", [])
        if not tasks_input:
            return {"created_count": 0, "tasks": []}

        now = _now()
        task_params = []
        created = []

        for task_data in tasks_input:
            entity_id = str(uuid.uuid4())
            task_props = {
                "title": task_data.get("title", ""),
                "description": task_data.get("description", ""),
                "status": task_data.get("status", "todo"),
                "priority": task_data.get("priority", "medium"),
                "dueDate": task_data.get("due_date") or None,
                "dueTime": task_data.get("due_time") or None,
                "category": task_data.get("category", "task"),
                "planId": task_data.get("plan_id") or None,
                "projectId": task_data.get("project_id") or None,
                "boardId": task_data.get("board_id") or None,
                "listId": task_data.get("list_id") or None,
                "issueKey": task_data.get("issue_key") or None,
                "phaseIndex": task_data.get("phase_index") if task_data.get("phase_index") is not None else None,
                "subPhaseId": task_data.get("sub_phase_id") or None,
                "lessonRef": None,
                "googleEventId": None,
                "userId": self.user_id or "",
                "rank": task_data.get("rank") if task_data.get("rank") is not None else datetime.now(UTC).timestamp(),
                "updatedAt": now,
                **_task_tracking_props(task_data, default_source="ai"),
            }
            props = json.dumps(task_props)
            task_params.append({"id": entity_id, "props": props})
            created.append({
                "id": entity_id,
                "title": task_data.get("title", ""),
                "status": task_props.get("status", "todo"),
                "priority": task_data.get("priority", "medium"),
                "category": task_data.get("category", "task"),
                "labels": task_props.get("labels", []),
                "source": task_props.get("source", "ai"),
                "created": True,
            })

        await run_write(
            "UNWIND $tasks AS t "
            "CREATE (e:EntityInstance:PlanningTask {"
            "id: t.id, entity_type: 'PlanningTask', "
            "properties: t.props, created_at: $now, updated_at: $now"
            "})",
            {"tasks": task_params, "now": now},
        )
        logger.info("Agent batch-created %d tasks", len(created))
        return {"created_count": len(created), "tasks": created}

    async def _list_tasks(self, args: dict) -> dict:
        status_filter = args.get("status")
        label_filter = args.get("label")
        plan_id_filter = args.get("plan_id")
        project_id_filter = args.get("project_id")
        board_id_filter = args.get("board_id")
        list_id_filter = args.get("list_id")
        blocked_filter = args.get("blocked")
        overdue_filter = args.get("overdue")
        limit = min(int(args.get("limit", 20)), 100)
        today = datetime.now(UTC).date().isoformat()

        rows = await run_query(
            "MATCH (e:EntityInstance:PlanningTask) "
            "RETURN e.id AS id, e.properties AS properties "
            "ORDER BY e.created_at DESC LIMIT 200",
            {},
        )

        tasks = []
        for row in rows:
            props = _parse_props(row.get("properties", "{}"))
            # Filter to current user
            if self.user_id and props.get("userId") != self.user_id:
                continue
            # Filter by status if requested
            if status_filter and props.get("status") != status_filter:
                continue
            if label_filter and label_filter not in (props.get("labels") or []):
                continue
            if plan_id_filter and props.get("planId") != plan_id_filter:
                continue
            if project_id_filter and props.get("projectId") != project_id_filter:
                continue
            if board_id_filter and props.get("boardId") != board_id_filter:
                continue
            if list_id_filter and props.get("listId") != list_id_filter:
                continue
            blockers = props.get("blockedBy") or []
            if blocked_filter is True and not blockers:
                continue
            if overdue_filter is True:
                due_date = props.get("dueDate")
                if not due_date or due_date >= today or props.get("status") == "done":
                    continue
            tasks.append({
                "id": row["id"],
                "title": props.get("title", ""),
                "status": props.get("status", "todo"),
                "priority": props.get("priority", "medium"),
                "dueDate": props.get("dueDate"),
                "category": props.get("category", "task"),
                "description": props.get("description", ""),
                "projectId": props.get("projectId"),
                "boardId": props.get("boardId"),
                "listId": props.get("listId"),
                "issueKey": props.get("issueKey"),
                "labels": props.get("labels", []),
                "assigneeName": props.get("assigneeName"),
                "estimateMinutes": props.get("estimateMinutes"),
                "spentMinutes": props.get("spentMinutes"),
                "blockedBy": blockers,
                "source": props.get("source"),
            })
            if len(tasks) >= limit:
                break

        return {"tasks": tasks, "total": len(tasks)}

    async def _update_task(self, args: dict) -> dict:
        import asyncio

        task_id = args.get("task_id", "")
        if not task_id:
            return {"error": "task_id is required"}

        rows = await run_query(
            "MATCH (e:EntityInstance {id: $id}) RETURN e.properties AS properties",
            {"id": task_id},
        )
        if not rows:
            return {"error": f"Task '{task_id}' not found"}

        existing = _parse_props(rows[0].get("properties", "{}"))

        # Merge only provided fields
        updates: dict[str, Any] = {}
        for key in ("title", "description", "status", "priority"):
            if args.get(key) is not None:
                updates[key] = args[key]
        for input_key, prop_key in {
            "due_date": "dueDate",
            "due_time": "dueTime",
            "category": "category",
            "project_id": "projectId",
            "board_id": "boardId",
            "list_id": "listId",
            "issue_key": "issueKey",
            "assignee_user_id": "assigneeUserId",
            "assignee_name": "assigneeName",
            "estimate_minutes": "estimateMinutes",
            "spent_minutes": "spentMinutes",
            "rank": "rank",
            "parent_task_id": "parentTaskId",
            "acceptance_criteria": "acceptanceCriteria",
        }.items():
            if input_key in args and args.get(input_key) is not None:
                updates[prop_key] = args[input_key]
        if "labels" in args:
            updates["labels"] = _optional_list(args.get("labels")) or []
        if "blocked_by" in args:
            updates["blockedBy"] = _optional_list(args.get("blocked_by")) or []
        updates["updatedAt"] = _now()

        merged = {**existing, **updates}
        await run_write(
            "MATCH (e:EntityInstance {id: $id}) "
            "SET e.properties = $props, e.updated_at = $now",
            {"id": task_id, "props": json.dumps(merged), "now": _now()},
        )

        # When a task is marked done, generate content for the next pending task in the plan
        if updates.get("status") == "done" and existing.get("status") != "done":
            plan_id = existing.get("planId") or existing.get("plan_id")
            if plan_id and self.user_id:
                asyncio.create_task(
                    self._generate_next_task_content(plan_id, task_id)
                )

        return {"id": task_id, "updated": True, **updates}

    async def _split_task(self, args: dict) -> dict:
        parent_id = args.get("task_id", "")
        subtasks = args.get("subtasks", [])
        if not parent_id:
            return {"error": "task_id is required"}
        if not subtasks:
            return {"created_count": 0, "tasks": []}

        parent_rows = await run_query(
            "MATCH (e:EntityInstance:PlanningTask {id: $id}) RETURN e.properties AS properties",
            {"id": parent_id},
        )
        if not parent_rows:
            return {"error": f"Task '{parent_id}' not found"}
        parent_props = _parse_props(parent_rows[0].get("properties", "{}"))

        enriched = []
        for index, subtask in enumerate(subtasks):
            enriched.append({
                **subtask,
                "plan_id": parent_props.get("planId"),
                "parent_task_id": parent_id,
                "category": parent_props.get("category", "task"),
                "priority": subtask.get("priority", parent_props.get("priority", "medium")),
                "rank": datetime.now(UTC).timestamp() + index,
                "source": "ai",
                "created_by": "ai",
            })
        return await self._create_multiple_tasks({"tasks": enriched})

    async def _prioritize_backlog(self, args: dict) -> dict:
        plan_id = args.get("plan_id")
        limit = min(int(args.get("limit", 50)), 100)
        rows = await run_query(
            "MATCH (e:EntityInstance:PlanningTask) RETURN e.id AS id, e.properties AS properties LIMIT 500",
            {},
        )

        priority_weight = {"high": 0, "medium": 1, "low": 2}
        candidates = []
        for row in rows:
            props = _parse_props(row.get("properties", "{}"))
            if self.user_id and props.get("userId") != self.user_id:
                continue
            if plan_id and props.get("planId") != plan_id:
                continue
            if props.get("status") == "done":
                continue
            candidates.append((row["id"], props))

        candidates.sort(key=lambda item: (
            priority_weight.get(item[1].get("priority", "medium"), 1),
            item[1].get("dueDate") or "9999-12-31",
            item[1].get("createdAt") or "",
        ))
        selected = candidates[:limit]
        now = _now()
        updates = []
        for index, (task_id, props) in enumerate(selected):
            merged = {**props, "rank": index + 1, "updatedAt": now}
            updates.append({"id": task_id, "props": json.dumps(merged)})
        if updates:
            await run_write(
                "UNWIND $tasks AS t "
                "MATCH (e:EntityInstance:PlanningTask {id: t.id}) "
                "SET e.properties = t.props, e.updated_at = $now",
                {"tasks": updates, "now": now},
            )
        return {
            "updated_count": len(updates),
            "tasks": [{"id": task_id, "title": props.get("title", ""), "rank": index + 1} for index, (task_id, props) in enumerate(selected)],
        }

    async def _detect_blocked_tasks(self, args: dict) -> dict:
        limit = min(int(args.get("limit", 20)), 100)
        rows = await run_query(
            "MATCH (e:EntityInstance:PlanningTask) RETURN e.id AS id, e.properties AS properties LIMIT 500",
            {},
        )
        blocked = []
        for row in rows:
            props = _parse_props(row.get("properties", "{}"))
            if self.user_id and props.get("userId") != self.user_id:
                continue
            if props.get("status") == "done":
                continue
            text = f"{props.get('title', '')} {props.get('description', '')}".lower()
            blockers = props.get("blockedBy") or []
            if blockers or any(word in text for word in ("bloque", "blocked", "waiting", "esperando")):
                blocked.append({
                    "id": row["id"],
                    "title": props.get("title", ""),
                    "status": props.get("status", "todo"),
                    "blockedBy": blockers,
                    "description": props.get("description", ""),
                })
            if len(blocked) >= limit:
                break
        return {"tasks": blocked, "total": len(blocked)}

    async def _suggest_next_task(self, args: dict) -> dict:
        prioritized = await self._prioritize_backlog({"plan_id": args.get("plan_id"), "limit": 25})
        tasks = prioritized.get("tasks", [])
        if not tasks:
            return {"task": None, "reason": "No hay tareas pendientes."}
        task_id = tasks[0]["id"]
        rows = await run_query(
            "MATCH (e:EntityInstance:PlanningTask {id: $id}) RETURN e.properties AS properties",
            {"id": task_id},
        )
        props = _parse_props(rows[0].get("properties", "{}")) if rows else {}
        return {
            "task": {
                "id": task_id,
                "title": props.get("title", tasks[0].get("title", "")),
                "priority": props.get("priority", "medium"),
                "dueDate": props.get("dueDate"),
                "estimateMinutes": props.get("estimateMinutes"),
            },
            "reason": "Elegida por prioridad, fecha límite y orden del tablero.",
        }

    async def _create_project(self, args: dict) -> dict:
        project_id = str(uuid.uuid4())
        now = _now()
        name = args.get("name", "").strip()
        key = (args.get("key") or name[:4] or "PROJ").upper()
        props = {
            "name": name,
            "key": key,
            "description": args.get("description", ""),
            "ownerUserId": self.user_id or "",
            "memberUserIds": [self.user_id] if self.user_id else [],
            "memberNames": [],
            "members": [],
            "createdAt": now,
            "updatedAt": now,
        }
        await run_write(
            "CREATE (e:EntityInstance:Project {id: $id, entity_type: 'Project', properties: $props, created_at: $now, updated_at: $now})",
            {"id": project_id, "props": json.dumps(props), "now": now},
        )
        return {"id": project_id, "created": True, **props}

    async def _create_board(self, args: dict) -> dict:
        board_id = str(uuid.uuid4())
        now = _now()
        props = {
            "projectId": args.get("project_id"),
            "name": args.get("name", "").strip(),
            "description": args.get("description", ""),
            "type": "kanban",
            "createdAt": now,
            "updatedAt": now,
        }
        await run_write(
            "CREATE (e:EntityInstance:Board {id: $id, entity_type: 'Board', properties: $props, created_at: $now, updated_at: $now})",
            {"id": board_id, "props": json.dumps(props), "now": now},
        )
        return {"id": board_id, "created": True, **props}

    async def _create_board_list(self, args: dict) -> dict:
        list_id = str(uuid.uuid4())
        now = _now()
        props = {
            "projectId": args.get("project_id"),
            "boardId": args.get("board_id"),
            "name": args.get("name", "").strip(),
            "description": args.get("description", ""),
            "order": args.get("order", datetime.now(UTC).timestamp()),
            "kind": args.get("maps_to_task_status", "todo"),
            "mapsToTaskStatus": args.get("maps_to_task_status", "todo"),
            "wipLimit": None,
            "createdAt": now,
            "updatedAt": now,
        }
        await run_write(
            "CREATE (e:EntityInstance:BoardList {id: $id, entity_type: 'BoardList', properties: $props, created_at: $now, updated_at: $now})",
            {"id": list_id, "props": json.dumps(props), "now": now},
        )
        return {"id": list_id, "created": True, **props}

    async def _move_task(self, args: dict) -> dict:
        return await self._update_task({
            "task_id": args.get("task_id"),
            "list_id": args.get("list_id"),
            "status": args.get("status") or "in_progress",
            "rank": args.get("rank") if args.get("rank") is not None else datetime.now(UTC).timestamp(),
        })

    async def _comment_task(self, args: dict) -> dict:
        comment_id = str(uuid.uuid4())
        now = _now()
        props = {
            "taskId": args.get("task_id"),
            "projectId": args.get("project_id"),
            "boardId": args.get("board_id"),
            "body": args.get("body", ""),
            "authorUserId": self.user_id or "ai",
            "authorName": "Latzu AI",
            "createdAt": now,
            "updatedAt": now,
        }
        await run_write(
            "CREATE (e:EntityInstance:TaskComment {id: $id, entity_type: 'TaskComment', properties: $props, created_at: $now, updated_at: $now})",
            {"id": comment_id, "props": json.dumps(props), "now": now},
        )
        return {"id": comment_id, "created": True, **props}

    async def _link_tasks(self, args: dict) -> dict:
        rel_id = str(uuid.uuid4())
        now = _now()
        await run_write(
            "MATCH (from:EntityInstance {id: $from_id}), (to:EntityInstance {id: $to_id}) "
            "CREATE (from)-[r:ENTITY_RELATIONSHIP {id: $id, relationship_type: $relationship_type, created_at: $now}]->(to)",
            {
                "id": rel_id,
                "from_id": args.get("from_task_id"),
                "to_id": args.get("to_task_id"),
                "relationship_type": args.get("relationship_type", "RELATES_TO"),
                "now": now,
            },
        )
        return {"id": rel_id, "created": True}

    async def _watch_task(self, args: dict) -> dict:
        task_id = args.get("task_id")
        rows = await run_query(
            "MATCH (e:EntityInstance:PlanningTask {id: $id}) RETURN e.properties AS properties",
            {"id": task_id},
        )
        if not rows:
            return {"error": f"Task '{task_id}' not found"}
        props = _parse_props(rows[0].get("properties", "{}"))
        watchers = list(props.get("watcherUserIds") or [])
        user_id = self.user_id or "ai"
        watching = args.get("watching", True)
        if watching and user_id not in watchers:
            watchers.append(user_id)
        if not watching:
            watchers = [item for item in watchers if item != user_id]
        props["watcherUserIds"] = watchers
        props["updatedAt"] = _now()
        await run_write(
            "MATCH (e:EntityInstance:PlanningTask {id: $id}) SET e.properties = $props, e.updated_at = $now",
            {"id": task_id, "props": json.dumps(props), "now": _now()},
        )
        return {"id": task_id, "watcherUserIds": watchers}

    async def _summarize_project_status(self, args: dict) -> dict:
        listed = await self._list_tasks({
            "project_id": args.get("project_id"),
            "board_id": args.get("board_id"),
            "limit": 500,
        })
        counts = {"todo": 0, "in_progress": 0, "done": 0}
        high_priority = []
        for task in listed.get("tasks", []):
            counts[task.get("status", "todo")] = counts.get(task.get("status", "todo"), 0) + 1
            if task.get("priority") == "high" and task.get("status") != "done":
                high_priority.append({"id": task.get("id"), "title": task.get("title")})
        return {"counts": counts, "high_priority_open": high_priority[:10], "total": listed.get("total", 0)}

    async def _prioritize_board(self, args: dict) -> dict:
        board_id = args.get("board_id")
        limit = min(int(args.get("limit", 50)), 100)
        rows = await run_query(
            "MATCH (e:EntityInstance:PlanningTask) RETURN e.id AS id, e.properties AS properties LIMIT 500",
            {},
        )
        priority_weight = {"high": 0, "medium": 1, "low": 2}
        candidates = []
        for row in rows:
            props = _parse_props(row.get("properties", "{}"))
            if props.get("boardId") != board_id or props.get("status") == "done":
                continue
            candidates.append((row["id"], props))
        candidates.sort(key=lambda item: (
            priority_weight.get(item[1].get("priority", "medium"), 1),
            item[1].get("dueDate") or "9999-12-31",
            item[1].get("rank") or 999999,
        ))
        updates = []
        now = _now()
        for index, (task_id, props) in enumerate(candidates[:limit]):
            props["rank"] = index + 1
            props["updatedAt"] = now
            updates.append({"id": task_id, "props": json.dumps(props)})
        if updates:
            await run_write(
                "UNWIND $tasks AS t MATCH (e:EntityInstance:PlanningTask {id: t.id}) SET e.properties = t.props, e.updated_at = $now",
                {"tasks": updates, "now": now},
            )
        return {"updated_count": len(updates), "tasks": [{"id": item["id"], "rank": i + 1} for i, item in enumerate(updates)]}

    async def _generate_next_task_content(self, plan_id: str, completed_task_id: str) -> None:
        """Find the next pending task in the plan and generate its content."""
        from apps.ai.services.study_content import generate_content_for_task, task_has_content

        try:
            task_rows = await run_query(
                """
                MATCH (e:EntityInstance:PlanningTask)
                WHERE e.properties CONTAINS $plan_id
                  AND e.properties CONTAINS $user_id
                RETURN e.id AS id, e.properties AS props, e.created_at AS created_at
                """,
                {"plan_id": plan_id, "user_id": self.user_id},
            )

            pending = []
            for r in task_rows:
                props = _parse_props(r.get("props", "{}"))
                if (
                    props.get("planId") == plan_id
                    and props.get("userId") == self.user_id
                    and props.get("status", "todo") not in ("done", "skipped")
                    and r["id"] != completed_task_id
                ):
                    pending.append({
                        "id": r["id"],
                        "due_date": props.get("dueDate") or "",
                        "created_at": r.get("created_at") or "",
                    })

            # No pending tasks in DB — try to unpack next week from pendingTasks
            if not pending:
                await self._create_next_week_tasks(plan_id)
                return

            # Sort by due date then creation order; take up to 3
            next_three = sorted(pending, key=lambda t: (t["due_date"], t["created_at"]))[:3]

            to_generate = [
                t["id"] for t in next_three
                if not await task_has_content(t["id"])
            ]
            if not to_generate:
                return

            import asyncio as _asyncio
            await _asyncio.gather(*[
                generate_content_for_task(task_id=tid, user_id=self.user_id)
                for tid in to_generate
            ])
            logger.info(
                "Auto-generated content for %d tasks (plan %s) after completing %s",
                len(to_generate), plan_id, completed_task_id,
            )
        except Exception as exc:
            logger.warning("Failed to auto-generate next task content: %s", exc)

    async def _create_next_week_tasks(self, plan_id: str) -> None:
        """Unpack the next week's tasks from plan.pendingTasks and persist them."""
        plan_rows = await run_query(
            "MATCH (e:EntityInstance:ActionPlan {id: $id}) RETURN e.properties AS props",
            {"id": plan_id},
        )
        if not plan_rows:
            return

        plan_props = _parse_props(plan_rows[0].get("props", "{}"))
        pending_raw = plan_props.get("pendingTasks")
        if not pending_raw:
            return

        try:
            pending_tasks: list[dict] = json.loads(pending_raw) if isinstance(pending_raw, str) else pending_raw
        except Exception:
            return
        if not pending_tasks:
            return

        days_per_week = 5
        try:
            schedule = json.loads(plan_props.get("schedule", "{}")) if isinstance(plan_props.get("schedule"), str) else plan_props.get("schedule", {})
            days_per_week = schedule.get("daysPerWeek", 5)
        except Exception:
            pass

        next_week, remaining = _split_first_week_tasks(pending_tasks, days_per_week=days_per_week)
        if not next_week:
            return

        now = _now()
        task_params = []
        first_task_id = None
        for td in next_week:
            task_id = str(uuid.uuid4())
            if first_task_id is None:
                first_task_id = task_id
            ctype = td.get("content_type", "task")
            task_props = json.dumps({
                "title":       td.get("title", ""),
                "description": td.get("description", ""),
                "status":      "todo",
                "priority":    td.get("priority", "medium"),
                "dueDate":     td.get("due_date") or None,
                "dueTime":     td.get("due_time") or None,
                "category":    ctype,
                "contentType": ctype,
                "phaseIndex":  td.get("phase_index"),
                "subPhaseId":  td.get("sub_phase_id") or None,
                "planId":      plan_id,
                "userId":      self.user_id or "",
            })
            task_params.append({"id": task_id, "props": task_props})

        await run_write(
            "UNWIND $tasks AS t "
            "CREATE (e:EntityInstance:PlanningTask {"
            "id: t.id, entity_type: 'PlanningTask', "
            "properties: t.props, created_at: $now, updated_at: $now"
            "})",
            {"tasks": task_params, "now": now},
        )

        # Update plan with remaining pending tasks
        plan_props["pendingTasks"] = json.dumps(remaining)
        await run_write(
            "MATCH (e:EntityInstance:ActionPlan {id: $id}) SET e.properties = $props",
            {"id": plan_id, "props": json.dumps(plan_props)},
        )

        # Generate content for the first task of the new week
        if first_task_id:
            from apps.ai.services.study_content import generate_content_for_task
            await generate_content_for_task(task_id=first_task_id, user_id=self.user_id)

        logger.info(
            "Unpacked next week: %d tasks for plan %s, %d still pending",
            len(next_week), plan_id, len(remaining),
        )

    # ── Knowledge tools ────────────────────────────────────────────────────────

    async def _create_knowledge_node(self, args: dict) -> dict:
        node_id = str(uuid.uuid4())
        now = _now()
        await run_write(
            "CREATE (n:KnowledgeNode {"
            "id: $id, name: $name, type: $type, content: $content, "
            "user_id: $uid, visibility: 'private', "
            "created_at: $now, updated_at: $now"
            "})",
            {
                "id": node_id,
                "name": args.get("name", ""),
                "type": args.get("node_type", "concept"),
                "content": args.get("content", ""),
                "uid": self.user_id or "",
                "now": now,
            },
        )
        if self.user_id:
            await run_write(
                "MATCH (u:User {id: $uid}), (n:KnowledgeNode {id: $nid}) "
                "MERGE (u)-[:OWNS]->(n)",
                {"uid": self.user_id, "nid": node_id},
            )
        logger.info("Agent created knowledge node %s: %r", node_id, args.get("name"))
        return {
            "id": node_id,
            "name": args.get("name", ""),
            "type": args.get("node_type", "concept"),
            "created": True,
        }

    # ── Flashcard tools ────────────────────────────────────────────────────────

    async def _create_flashcard_deck(self, args: dict) -> dict:
        from apps.ai.services.srs import create_deck, create_flashcard
        if not self.user_id:
            return {"error": "User not authenticated"}

        deck_name = args.get("deck_name", "")
        description = args.get("description", "")
        color = args.get("color", "teal")
        cards_input = args.get("cards", [])

        if not cards_input:
            return {"error": "No cards provided"}

        deck = await create_deck(self.user_id, deck_name, description, color)
        deck_id = deck["id"]

        created_cards = []
        for card in cards_input:
            front = card.get("front", "").strip()
            back = card.get("back", "").strip()
            if not front or not back:
                continue
            try:
                c = await create_flashcard(deck_id, front, back)
                created_cards.append({"front": c["front"], "back": c["back"]})
            except Exception as exc:
                logger.warning("Failed to create card in deck %s: %s", deck_id, exc)

        logger.info("Agent created deck %s (%r) with %d cards", deck_id, deck_name, len(created_cards))
        return {
            "deck_id": deck_id,
            "deck_name": deck_name,
            "color": color,
            "cards_created": len(created_cards),
            "created": True,
        }

    async def _get_learning_progress(self, _args: dict) -> dict:
        if not self.user_id:
            return {"error": "User not authenticated"}

        now = datetime.now(UTC).isoformat()
        today_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        week_start = (datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
                      - timedelta(days=datetime.now(UTC).weekday())).isoformat()

        # Tasks — properties is a JSON string; filter by user_id substring then parse
        task_rows = await run_query(
            """
            MATCH (e:EntityInstance:PlanningTask)
            WHERE e.properties CONTAINS $user_id
            RETURN e.properties AS props, e.updated_at AS updated_at
            LIMIT 500
            """,
            {"user_id": self.user_id},
        )
        total_done = total_pending = done_today = done_this_week = 0
        for r in task_rows:
            props = _parse_props(r.get("props", "{}"))
            if props.get("userId") != self.user_id:
                continue
            status = props.get("status", "todo")
            updated = r.get("updated_at") or ""
            if status == "done":
                total_done += 1
                if updated >= today_start:
                    done_today += 1
                if updated >= week_start:
                    done_this_week += 1
            else:
                total_pending += 1

        # Flashcards
        flash_rows = await run_query(
            """
            MATCH (d:Deck {user_id: $uid})-[:CONTAINS]->(f:Flashcard)
            RETURN count(f) AS total_cards,
                   sum(CASE WHEN f.due_date <= $now THEN 1 ELSE 0 END) AS due_now,
                   count(DISTINCT d) AS deck_count
            """,
            {"uid": self.user_id, "now": now},
        )
        flash_stats = flash_rows[0] if flash_rows else {}

        # Active plans
        plan_rows = await run_query(
            """
            MATCH (e:EntityInstance:ActionPlan)
            WHERE e.properties CONTAINS $user_id
            RETURN e.properties AS props
            LIMIT 100
            """,
            {"user_id": self.user_id},
        )
        active_plans = sum(
            1 for r in plan_rows
            if _parse_props(r.get("props", "{}")).get("status") == "active"
            and _parse_props(r.get("props", "{}")).get("userId") == self.user_id
        )

        knowledge_rows = await run_query(
            "MATCH (n:KnowledgeNode {user_id: $uid}) RETURN count(n) AS total_nodes",
            {"uid": self.user_id},
        )
        knowledge_count = int(knowledge_rows[0].get("total_nodes", 0)) if knowledge_rows else 0

        return {
            "tasks": {
                "completed_total": total_done,
                "pending": total_pending,
                "completed_today": done_today,
                "completed_this_week": done_this_week,
            },
            "flashcards": {
                "total_cards": int(flash_stats.get("total_cards") or 0),
                "due_for_review": int(flash_stats.get("due_now") or 0),
                "deck_count": int(flash_stats.get("deck_count") or 0),
            },
            "plans": {
                "active": active_plans,
            },
            "knowledge_nodes": knowledge_count,
        }

    async def _get_due_flashcards(self, args: dict) -> dict:
        if not self.user_id:
            return {"error": "User not authenticated"}

        limit = min(int(args.get("limit", 15)), 50)
        now = datetime.now(UTC).isoformat()

        rows = await run_query(
            """
            MATCH (d:Deck {user_id: $uid})-[:CONTAINS]->(f:Flashcard)
            WHERE f.due_date <= $now
            RETURN d.name AS deck_name, d.id AS deck_id,
                   f.id AS card_id, f.front AS front, f.back AS back,
                   f.reps AS reps, f.interval AS interval
            ORDER BY f.due_date ASC
            LIMIT $limit
            """,
            {"uid": self.user_id, "now": now, "limit": limit},
        )

        by_deck: dict[str, dict] = {}
        for r in rows:
            dk = r["deck_name"]
            if dk not in by_deck:
                by_deck[dk] = {"deck_id": r["deck_id"], "deck_name": dk, "cards": []}
            by_deck[dk]["cards"].append({
                "id": r["card_id"],
                "front": r["front"],
                "back": r["back"],
                "reps": r["reps"],
            })

        return {
            "total_due": len(rows),
            "decks": list(by_deck.values()),
        }

    # ── Workspace tools ────────────────────────────────────────────────────────

    async def _create_workspace(self, args: dict) -> dict:
        ws_id = str(uuid.uuid4())
        now = _now()
        import json as _json
        props = _json.dumps({
            "title": args.get("title", ""),
            "description": args.get("description", ""),
            "icon": args.get("icon", "📁"),
            "userId": self.user_id or "",
        })
        await run_write(
            "CREATE (e:EntityInstance:Workspace {"
            "id: $id, entity_type: 'Workspace', "
            "properties: $props, created_at: $now, updated_at: $now"
            "})",
            {"id": ws_id, "props": props, "now": now},
        )
        logger.info("Agent created workspace %s: %r", ws_id, args.get("title"))
        return {"id": ws_id, "title": args.get("title", ""), "created": True}

    async def _create_workspace_page(self, args: dict) -> dict:
        page_id = str(uuid.uuid4())
        now = _now()
        import json as _json
        # Use timestamp-based order so pages appear in creation order
        order = int(datetime.now(UTC).timestamp() * 1000)
        props = _json.dumps({
            "workspaceId": args.get("workspace_id", ""),
            "parentId": args.get("parent_id") or None,
            "title": args.get("title", ""),
            "icon": "📄",
            "pageType": args.get("page_type", "page"),
            "content": args.get("content", ""),
            "mediaUrl": None,
            "order": order,
            "userId": self.user_id or "",
        })
        await run_write(
            "CREATE (e:EntityInstance:WorkspacePage {"
            "id: $id, entity_type: 'WorkspacePage', "
            "properties: $props, created_at: $now, updated_at: $now"
            "})",
            {"id": page_id, "props": props, "now": now},
        )
        logger.info("Agent created workspace page %s: %r", page_id, args.get("title"))
        return {"id": page_id, "title": args.get("title", ""), "workspace_id": args.get("workspace_id", ""), "created": True}

    async def _search_knowledge(self, args: dict) -> dict:
        limit = min(int(args.get("limit", 5)), 20)
        try:
            results = await vector_search(
                args.get("query", ""),
                top_k=limit,
                min_score=0.6,
                user_id=self.user_id,
            )
        except Exception as exc:
            logger.warning("Knowledge search failed: %s", exc)
            return {"results": [], "error": str(exc)}
        return {
            "results": [
                {
                    "id": r["id"],
                    "name": r["name"],
                    "type": r["type"],
                    "content": r.get("content", ""),
                    "score": round(r["score"], 3),
                }
                for r in results
            ],
            "total": len(results),
        }

    # ── Study agent tools ──────────────────────────────────────────────────────

    async def _record_study_outcome(self, args: dict) -> dict:
        from apps.ai.services.study_outcomes import record_outcome
        if not self.user_id:
            return {"error": "User not authenticated"}
        task_id = args.get("task_id", "")
        if not task_id:
            return {"error": "task_id is required"}
        otype = args.get("outcome_type", "reading")
        data: dict = {"notes": args.get("notes", "")}
        if otype == "quiz":
            correct = args.get("score_correct", 0)
            total = args.get("score_total", 1)
            data.update({
                "score_correct": correct,
                "score_total": total,
                "score_pct": round((correct / total) * 100) if total else 0,
            })
        elif otype == "flashcard":
            data["cards_reviewed"] = args.get("cards_reviewed", 0)
        if args.get("duration_minutes"):
            data["duration_minutes"] = args["duration_minutes"]
        outcome_id = await record_outcome(self.user_id, task_id, otype, data)
        return {"outcome_id": outcome_id, "recorded": True, "data": data}

    async def _get_plan_details(self, args: dict) -> dict:
        from apps.ai.services.study_outcomes import get_plan_performance_summary
        if not self.user_id:
            return {"error": "User not authenticated"}
        plan_id = args.get("plan_id", "")
        if not plan_id:
            return {"error": "plan_id is required"}

        # Fetch plan node
        plan_rows = await run_query(
            "MATCH (e:EntityInstance:ActionPlan {id: $id}) RETURN e.properties AS props",
            {"id": plan_id},
        )
        if not plan_rows:
            return {"error": f"Plan '{plan_id}' not found"}
        plan_props = _parse_props(plan_rows[0].get("props", "{}"))

        # Fetch tasks
        task_rows = await run_query(
            """
            MATCH (t:EntityInstance:PlanningTask)
            WHERE t.properties CONTAINS $plan_id AND t.properties CONTAINS $uid
            RETURN t.id AS id, t.properties AS props
            ORDER BY t.created_at ASC
            """,
            {"plan_id": plan_id, "uid": self.user_id},
        )
        tasks = []
        for r in task_rows:
            tp = _parse_props(r.get("props", "{}"))
            if tp.get("planId") != plan_id or tp.get("userId") != self.user_id:
                continue
            tasks.append({
                "id": r["id"],
                "title": tp.get("title", ""),
                "status": tp.get("status", "todo"),
                "dueDate": tp.get("dueDate"),
                "contentType": tp.get("contentType", tp.get("category", "task")),
                "priority": tp.get("priority", "medium"),
                "phaseIndex": tp.get("phaseIndex"),
            })

        perf = await get_plan_performance_summary(self.user_id, plan_id)

        return {
            "plan_id": plan_id,
            "title": plan_props.get("title", ""),
            "goal": plan_props.get("goal", ""),
            "status": plan_props.get("status", "active"),
            "tasks": tasks,
            "performance": perf,
        }

    async def _adapt_plan_tasks(self, args: dict) -> dict:
        if not self.user_id:
            return {"error": "User not authenticated"}
        plan_id = args.get("plan_id", "")
        actions = args.get("actions", [])
        reason = args.get("reason", "")
        results = []
        now = _now()

        for action in actions:
            act = action.get("action", "")
            if act == "reschedule":
                task_id = action.get("task_id", "")
                new_date = action.get("new_due_date", "")
                if task_id and new_date:
                    rows = await run_query(
                        "MATCH (t:EntityInstance {id: $id}) RETURN t.properties AS props",
                        {"id": task_id},
                    )
                    if rows:
                        props = _parse_props(rows[0].get("props", "{}"))
                        props["dueDate"] = new_date
                        await run_write(
                            "MATCH (t:EntityInstance {id: $id}) SET t.properties = $props, t.updated_at = $now",
                            {"id": task_id, "props": json.dumps(props), "now": now},
                        )
                        results.append({"action": "reschedule", "task_id": task_id, "new_due_date": new_date, "ok": True})

            elif act == "reprioritize":
                task_id = action.get("task_id", "")
                new_priority = action.get("new_priority", "medium")
                if task_id:
                    rows = await run_query(
                        "MATCH (t:EntityInstance {id: $id}) RETURN t.properties AS props",
                        {"id": task_id},
                    )
                    if rows:
                        props = _parse_props(rows[0].get("props", "{}"))
                        props["priority"] = new_priority
                        await run_write(
                            "MATCH (t:EntityInstance {id: $id}) SET t.properties = $props, t.updated_at = $now",
                            {"id": task_id, "props": json.dumps(props), "now": now},
                        )
                        results.append({"action": "reprioritize", "task_id": task_id, "new_priority": new_priority, "ok": True})

            elif act == "skip":
                task_id = action.get("task_id", "")
                if task_id:
                    rows = await run_query(
                        "MATCH (t:EntityInstance {id: $id}) RETURN t.properties AS props",
                        {"id": task_id},
                    )
                    if rows:
                        props = _parse_props(rows[0].get("props", "{}"))
                        props["status"] = "done"
                        props["skipped"] = True
                        await run_write(
                            "MATCH (t:EntityInstance {id: $id}) SET t.properties = $props, t.updated_at = $now",
                            {"id": task_id, "props": json.dumps(props), "now": now},
                        )
                        results.append({"action": "skip", "task_id": task_id, "ok": True})

            elif act == "add_review":
                review_title = action.get("review_title", "Repaso")
                review_due = action.get("review_due_date", "")
                ctype = action.get("review_content_type", "quiz")
                new_id = str(uuid.uuid4())
                props = json.dumps({
                    "title": review_title,
                    "description": f"Tarea de repaso adaptada: {reason}",
                    "status": "todo",
                    "priority": "high",
                    "dueDate": review_due or None,
                    "category": ctype,
                    "contentType": ctype,
                    "planId": plan_id,
                    "userId": self.user_id,
                    "isAdaptive": True,
                })
                await run_write(
                    "CREATE (t:EntityInstance:PlanningTask {id: $id, entity_type: 'PlanningTask', "
                    "properties: $props, created_at: $now, updated_at: $now})",
                    {"id": new_id, "props": props, "now": now},
                )
                results.append({"action": "add_review", "new_task_id": new_id, "title": review_title, "ok": True})

        logger.info("Adapted plan %s: %d actions, reason: %s", plan_id, len(results), reason)
        return {"plan_id": plan_id, "reason": reason, "actions_applied": results}

    async def _get_study_predictions(self, args: dict) -> dict:
        if not self.user_id:
            return {"error": "User not authenticated"}
        from datetime import timezone
        today = datetime.now(UTC)

        # Get progress
        progress = await self._get_learning_progress({})
        plan_id = args.get("plan_id")

        # Get upcoming pending tasks
        task_rows = await run_query(
            """
            MATCH (t:EntityInstance:PlanningTask)
            WHERE t.properties CONTAINS $uid
            RETURN t.id AS id, t.properties AS props
            ORDER BY t.created_at ASC LIMIT 300
            """,
            {"uid": self.user_id},
        )
        pending_tasks = []
        overdue = []
        for r in task_rows:
            props = _parse_props(r.get("props", "{}"))
            if props.get("userId") != self.user_id:
                continue
            if plan_id and props.get("planId") != plan_id:
                continue
            if props.get("status") == "done":
                continue
            due = props.get("dueDate")
            task_info = {
                "id": r["id"],
                "title": props.get("title", ""),
                "dueDate": due,
                "contentType": props.get("contentType", "task"),
                "planId": props.get("planId"),
            }
            if due and due < today.strftime("%Y-%m-%d"):
                overdue.append(task_info)
            else:
                pending_tasks.append(task_info)

        # Predict next 3 days
        next_tasks = sorted(
            [t for t in pending_tasks if t.get("dueDate")],
            key=lambda x: x["dueDate"],
        )[:5]

        due_flashcards = progress.get("flashcards", {}).get("due_for_review", 0)
        completion_rate = 0
        total_done = progress.get("tasks", {}).get("completed_total", 0)
        total_pending = progress.get("tasks", {}).get("pending", 0)
        total = total_done + total_pending
        if total > 0:
            completion_rate = round((total_done / total) * 100)

        recommendations = []
        if due_flashcards > 0:
            recommendations.append(f"Repasa {due_flashcards} flashcards vencidas — mantén tu racha de memoria espaciada")
        if overdue:
            recommendations.append(f"Tienes {len(overdue)} tarea(s) atrasada(s) — prioriza estas primero")
        if next_tasks:
            recommendations.append(f"Tu próxima tarea: '{next_tasks[0]['title']}' ({next_tasks[0].get('dueDate', 'sin fecha')})")
        if completion_rate < 40 and total > 5:
            recommendations.append("Tu tasa de completación es baja — considera revisar el plan con tu asesor de estudio")
        elif completion_rate >= 80:
            recommendations.append("¡Excelente ritmo! Vas por buen camino para completar el plan a tiempo")

        return {
            "completion_rate": completion_rate,
            "overdue_tasks": len(overdue),
            "pending_tasks": len(pending_tasks),
            "due_flashcards": due_flashcards,
            "upcoming_tasks": next_tasks,
            "recommendations": recommendations,
        }

    async def _generate_proactive_insight(self, args: dict) -> dict:
        from apps.ai.services.organizer import create_agent_actions
        if not self.user_id:
            return {"error": "User not authenticated"}
        message = args.get("message", "")
        insight_type = args.get("insight_type", "insight")
        if not message:
            return {"error": "message is required"}
        ids = await create_agent_actions(self.user_id, [{
            "type": insight_type if insight_type in {"insight", "reminder", "nudge", "celebration", "redirect"} else "insight",
            "message": message,
            "visibility": "ambient",
            "deliver_at": "now",
        }])
        return {"action_id": ids[0] if ids else None, "created": bool(ids)}

    async def _generate_task_content(self, args: dict) -> dict:
        from apps.ai.services.study_content import generate_content_for_task
        if not self.user_id:
            return {"error": "User not authenticated"}
        task_id = args.get("task_id", "")
        if not task_id:
            return {"error": "task_id is required"}
        return await generate_content_for_task(
            task_id=task_id,
            user_id=self.user_id,
            adaptation_notes=args.get("adaptation_notes"),
        )

    # ── Scheduling tools ────────────────────────────────────────────────────────

    async def _schedule_event(self, args: dict) -> dict:
        from apps.ai.services import scheduler
        if not self.user_id:
            return {"error": "User not authenticated"}
        kind = args.get("kind", "")
        title = args.get("title", "")
        when_iso = args.get("when_iso", "")
        if not kind or not title or not when_iso:
            return {"error": "kind, title, and when_iso are required"}
        try:
            event = await scheduler.schedule_event(
                user_id=self.user_id,
                kind=kind,
                title=title,
                when_iso=when_iso,
                description=args.get("description", ""),
                duration_minutes=args.get("duration_minutes"),
                reminder_minutes_before=args.get("reminder_minutes_before"),
                related_target_id=args.get("related_target_id"),
                created_by="agent",
                channels=args.get("channels"),
            )
            return {
                "scheduled": True,
                "event_id": event["id"],
                "scheduled_at": event["scheduled_at"],
                "kind": event["kind"],
                "title": event["title"],
                "channels": event["channels"],
            }
        except ValueError as exc:
            return {"error": str(exc)}

    async def _list_upcoming_events(self, args: dict) -> dict:
        from apps.ai.services import scheduler
        if not self.user_id:
            return {"error": "User not authenticated"}
        days_ahead = int(args.get("days_ahead") or 7)
        events = await scheduler.list_upcoming(self.user_id, days_ahead=days_ahead, limit=50)
        return {
            "count": len(events),
            "events": [
                {
                    "id": e["id"],
                    "kind": e["kind"],
                    "title": e["title"],
                    "scheduled_at": e["scheduled_at"],
                    "duration_minutes": e["duration_minutes"],
                    "status": e["status"],
                }
                for e in events
            ],
        }

    async def _cancel_event(self, args: dict) -> dict:
        from apps.ai.services import scheduler
        if not self.user_id:
            return {"error": "User not authenticated"}
        event_id = args.get("event_id", "")
        if not event_id:
            return {"error": "event_id is required"}
        ok = await scheduler.cancel_event(event_id, self.user_id)
        return {"cancelled": ok}

    # ── Mentor tools ──────────────────────────────────────────────────────────

    async def _regenerate_next_tasks(self, args: dict) -> dict:
        from apps.ai.services.goal_engine import generate_next_tasks
        if not self.user_id:
            return {"error": "User not authenticated"}
        plan_id = args.get("plan_id", "")
        if not plan_id:
            return {"error": "plan_id is required"}
        n = max(1, min(int(args.get("n") or 3), 5))
        created = await generate_next_tasks(plan_id=plan_id, user_id=self.user_id, n=n)
        return {
            "plan_id": plan_id,
            "created": created,
            "message": (
                f"Generé {created} tareas nuevas en el plan."
                if created > 0
                else "No se pudieron generar tareas nuevas (ver logs)."
            ),
        }

    async def _detect_or_create_goal(self, args: dict) -> dict:
        from apps.ai.services.goal_engine import create_goal, get_user_goals
        if not self.user_id:
            return {"error": "User not authenticated"}
        raw = (args.get("raw_statement") or "").strip()
        if not raw:
            return {"error": "raw_statement is required"}
        title = (args.get("title") or "").strip() or raw[:60]

        # De-dup against existing goals (case-insensitive title match)
        existing = await get_user_goals(self.user_id)
        for g in existing:
            if g["title"].lower() == title.lower():
                return {
                    "goal_id": g["id"],
                    "created": False,
                    "message": "Esta meta ya existía — no la duplico.",
                }

        goal = await create_goal(self.user_id, title=title, raw_statement=raw)
        return {
            "goal_id": goal.get("id"),
            "title": title,
            "created": True,
            "message": (
                "Meta registrada. La voy a clarificar en las próximas reflexiones "
                "preguntándote lo necesario antes de armar un plan."
            ),
        }

    async def _update_goal_field(self, args: dict) -> dict:
        from apps.ai.services.goal_engine import update_goal_field, get_goal
        if not self.user_id:
            return {"error": "User not authenticated"}
        goal_id = args.get("goal_id", "")
        field = (args.get("field") or "").strip()
        value = args.get("value", "")
        allowed = {"main_blocker", "current_level", "deadline", "time_per_week", "status", "why"}
        if field not in allowed:
            return {"error": f"field must be one of {sorted(allowed)}"}
        # Confirm the goal belongs to this user before mutating
        goal = await get_goal(goal_id, self.user_id)
        if not goal:
            return {"error": "Goal not found"}
        await update_goal_field(goal_id, field, str(value))
        return {"goal_id": goal_id, "field": field, "value": value, "updated": True}

    async def _mark_goal_blocker(self, args: dict) -> dict:
        return await self._update_goal_field({
            "goal_id": args.get("goal_id"),
            "field": "main_blocker",
            "value": args.get("blocker_text", ""),
        })

