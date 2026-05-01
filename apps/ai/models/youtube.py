from pydantic import BaseModel, HttpUrl


class YouTubeProcessRequest(BaseModel):
    url: str


class YouTubeProcessResponse(BaseModel):
    video_id: str
    content_type: str
    nodes_created: int
    relationships_created: int
    summary: str
