"""Text-to-Speech endpoint using Gemini 2.5 Flash Lite TTS.

POST /tts   — accepts { "text": "...", "voice": "Kore" }
             returns audio/wav (24kHz, 16-bit, mono PCM wrapped in WAV)
"""

import base64
import io
import re
import wave

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from google.genai import types
from pydantic import BaseModel, Field

from apps.ai.services.gemini import _get_client
from core.auth import CurrentUser, get_current_user

router = APIRouter(prefix="/tts", tags=["tts"])

_VOICES = {"Aoede", "Charon", "Fenrir", "Kore", "Puck"}
_MAX_CHARS = 4000


def _strip_markdown(text: str) -> str:
    text = re.sub(r"```[\s\S]*?```", " ", text)
    text = re.sub(r"`[^`]+`", " ", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"^\|[^\n]+\|$", " ", text, flags=re.MULTILINE)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*{1,3}([^*\n]+)\*{1,3}", r"\1", text)
    text = re.sub(r"^[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\d+\.\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()


def _parse_sample_rate(mime_type: str) -> int:
    """Extract sample rate from MIME type like 'audio/L16;rate=24000;channels=1'."""
    m = re.search(r"rate=(\d+)", mime_type or "")
    return int(m.group(1)) if m else 24000


def _to_wav(audio_data: bytes | str, sample_rate: int = 24000) -> bytes:
    # SDK 1.x returns bytes directly; older/REST paths return base64 str
    if isinstance(audio_data, str):
        audio_data = base64.b64decode(audio_data)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)          # 16-bit signed
        wf.setframerate(sample_rate)
        wf.writeframes(audio_data)
    return buf.getvalue()


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=_MAX_CHARS)
    voice: str = Field("Kore")


@router.post("")
async def text_to_speech(
    body: TTSRequest,
    user: CurrentUser = Depends(get_current_user),
):
    if body.voice not in _VOICES:
        raise HTTPException(
            status_code=400,
            detail=f"Voice debe ser uno de: {', '.join(sorted(_VOICES))}",
        )

    text = _strip_markdown(body.text)[:_MAX_CHARS]
    if not text:
        raise HTTPException(status_code=400, detail="El texto está vacío después de limpiar el markdown")

    client = _get_client()
    response = await client.aio.models.generate_content(
        model="gemini-2.5-flash-preview-tts",
        contents=text,
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=body.voice
                    )
                )
            ),
        ),
    )

    part = response.candidates[0].content.parts[0]
    sample_rate = _parse_sample_rate(part.inline_data.mime_type or "")
    wav_bytes = _to_wav(part.inline_data.data, sample_rate)

    return Response(
        content=wav_bytes,
        media_type="audio/wav",
        headers={"Cache-Control": "no-store"},
    )
