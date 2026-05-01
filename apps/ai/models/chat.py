from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


class ChatMessage(BaseModel):
    role: MessageRole
    content: str
    timestamp: datetime | None = None
    metadata: dict[str, Any] = {}


class ChatSession(BaseModel):
    session_id: str
    title: str = "New chat"
    created_at: datetime | None = None
    updated_at: datetime | None = None
    message_count: int = 0


class AgentAction(BaseModel):
    """A single tool call executed by the AI agent."""
    tool_name: str
    args: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    status: str = "success"  # "success" | "error"


class ChatEvent(BaseModel):
    """A real-time event emitted by the agent loop during a chat turn."""
    # "tool_start" | "tool_complete" | "reply" | "done" | "error"
    event_type: str
    # present for tool_start / tool_complete
    tool_name: str | None = None
    args: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    status: str | None = None  # "success" | "error"
    # present for reply / done
    reply: str | None = None
    session_id: str | None = None
    sources: list[dict[str, Any]] | None = None
    quick_replies: list[str] | None = None


class SendMessageRequest(BaseModel):
    session_id: str | None = Field(
        None, description="Omit to create a new session automatically"
    )
    message: str = Field(..., min_length=1)
    use_rag: bool = Field(True, description="Include knowledge graph context in response")


class SendMessageResponse(BaseModel):
    session_id: str
    reply: str
    sources: list[dict[str, Any]] = Field(
        default_factory=list, description="Knowledge nodes used as RAG context"
    )
    actions: list[AgentAction] = Field(
        default_factory=list, description="Tool calls executed by the agent"
    )
    quick_replies: list[str] = Field(
        default_factory=list, description="Contextual follow-up suggestions for the user"
    )


class SessionHistoryResponse(BaseModel):
    session_id: str
    messages: list[ChatMessage]
