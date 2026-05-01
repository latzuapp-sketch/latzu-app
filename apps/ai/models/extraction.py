from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ContentType(StrEnum):
    NARRATIVE = "narrative"
    INFORMATIVE = "informative"
    UNIVERSAL = "universal"


class KnowledgeNode(BaseModel):
    id: str
    name: str
    type: str
    content: str = ""
    properties: dict[str, Any] = {}


class KnowledgeRelationship(BaseModel):
    source_id: str
    target_id: str
    type: str
    properties: dict[str, Any] = {}


class ExtractionResult(BaseModel):
    content_type: ContentType
    nodes: list[KnowledgeNode] = []
    relationships: list[KnowledgeRelationship] = []
    summary: str = ""
    source_ref: str = ""


class ExtractionRequest(BaseModel):
    text: str = Field(..., min_length=10)
    source_ref: str = ""
    hint: ContentType | None = Field(
        None, description="Force a specific extraction strategy (optional)"
    )


class ExtractionResponse(BaseModel):
    content_type: ContentType
    nodes_created: int
    relationships_created: int
    summary: str
    source_ref: str
