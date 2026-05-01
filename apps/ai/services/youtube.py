"""YouTube service — fetch transcript from URL and extract knowledge graph."""

import logging
import re

from apps.ai.models.extraction import ContentType, ExtractionRequest, ExtractionResponse
from apps.ai.services.extraction import extract_and_save

logger = logging.getLogger(__name__)


def _extract_video_id(url: str) -> str | None:
    """Parse YouTube video ID from various URL formats."""
    patterns = [
        r"(?:v=|/v/|youtu\.be/|/embed/)([A-Za-z0-9_-]{11})",
    ]
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return None


async def fetch_transcript(video_id: str) -> str:
    """Fetch transcript text for a YouTube video ID."""
    import asyncio

    from youtube_transcript_api import YouTubeTranscriptApi

    def _get():
        transcript_list = YouTubeTranscriptApi.get_transcript(video_id)
        return " ".join(entry["text"] for entry in transcript_list)

    try:
        text = await asyncio.to_thread(_get)
        logger.info("Fetched transcript for video %s (%d chars)", video_id, len(text))
        return text
    except Exception as exc:
        logger.error("Transcript fetch failed for %s: %s", video_id, exc)
        raise ValueError(f"Could not fetch transcript for video '{video_id}': {exc}") from exc


async def process_youtube_url(
    url: str,
    user_id: str | None = None,
    visibility: str = "private",
) -> ExtractionResponse:
    """Full pipeline: URL → transcript → knowledge extraction → Neo4j."""
    video_id = _extract_video_id(url)
    if not video_id:
        raise ValueError(f"Could not parse a YouTube video ID from URL: {url}")

    transcript = await fetch_transcript(video_id)

    request = ExtractionRequest(
        text=transcript,
        source_ref=f"youtube:{video_id}",
        hint=None,  # Let the classifier decide
    )

    return await extract_and_save(request, user_id=user_id, visibility=visibility)
