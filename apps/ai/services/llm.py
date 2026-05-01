"""Provider dispatch layer — routes LLM calls to Gemini or Azure OpenAI.

Set AI_PROVIDER=azure_openai in your .env to switch providers.
All other AI services import from this module instead of gemini.py directly.

Model slots (all configurable in .env):
  AI_MODEL_NAME      — default chat / RAG calls
  AGENT_MODEL_NAME   — interactive chat agent + all background reflection agents
  CONTENT_MODEL_NAME — quiz/lesson/flashcard generation
"""

from collections.abc import Callable
from typing import Any

from core.config import get_settings


def _use_azure() -> bool:
    return get_settings().ai_provider == "azure_openai"


def get_agent_model() -> str:
    """Return the model name to use for all agent reasoning calls.

    Background agents (organizer, books, planning) use AGENT_MODEL_NAME so
    the user can set a smarter model in .env without touching code.
    e.g. AGENT_MODEL_NAME=gemini-2.5-pro
    """
    return get_settings().agent_model_name


async def generate(
    prompt: str,
    *,
    system_instruction: str | None = None,
    model_name: str | None = None,
    temperature: float = 0.4,
    max_tokens: int = 8192,
) -> str:
    if _use_azure():
        from apps.ai.services.azure_openai import generate as _fn
    else:
        from apps.ai.services.gemini import generate as _fn  # type: ignore[assignment]
    return await _fn(
        prompt,
        system_instruction=system_instruction,
        model_name=model_name,
        temperature=temperature,
        max_tokens=max_tokens,
    )


async def generate_json(
    prompt: str,
    *,
    system_instruction: str | None = None,
    model_name: str | None = None,
    temperature: float = 0.2,
) -> Any:
    if _use_azure():
        from apps.ai.services.azure_openai import generate_json as _fn
    else:
        from apps.ai.services.gemini import generate_json as _fn  # type: ignore[assignment]
    return await _fn(
        prompt,
        system_instruction=system_instruction,
        model_name=model_name,
        temperature=temperature,
    )


async def chat_turn(
    history: list[dict],
    user_message: str,
    *,
    system_instruction: str | None = None,
    model_name: str | None = None,
    temperature: float = 0.7,
) -> str:
    if _use_azure():
        from apps.ai.services.azure_openai import chat_turn as _fn
    else:
        from apps.ai.services.gemini import chat_turn as _fn  # type: ignore[assignment]
    return await _fn(
        history,
        user_message,
        system_instruction=system_instruction,
        model_name=model_name,
        temperature=temperature,
    )


async def agent_chat_turn(
    history: list[dict],
    user_message: str,
    tool_executor: Any,
    *,
    attachment_parts: list[dict] | None = None,
    system_instruction: str | None = None,
    model_name: str | None = None,
    temperature: float = 0.7,
    max_tool_calls: int = 10,
    on_event: Callable | None = None,
    tools_override: list | None = None,
    force_tools: list[str] | None = None,
) -> tuple[str, list]:
    if _use_azure():
        from apps.ai.services.azure_openai import agent_chat_turn as _fn
    else:
        from apps.ai.services.gemini import agent_chat_turn as _fn  # type: ignore[assignment]
    return await _fn(
        history,
        user_message,
        tool_executor,
        attachment_parts=attachment_parts,
        system_instruction=system_instruction,
        model_name=model_name,
        temperature=temperature,
        max_tool_calls=max_tool_calls,
        on_event=on_event,
        tools_override=tools_override,
        force_tools=force_tools,
    )
