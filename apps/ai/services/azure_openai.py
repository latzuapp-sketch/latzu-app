"""Azure OpenAI client wrapper — mirrors the gemini.py interface."""

import json
import logging
import re
from collections.abc import Callable
from typing import Any

from core.config import get_settings

logger = logging.getLogger(__name__)

_client = None


def _get_client():
    global _client
    if _client is None:
        from openai import AsyncAzureOpenAI
        settings = get_settings()
        if not settings.azure_openai_api_key:
            raise RuntimeError(
                "AZURE_OPENAI_API_KEY is not set. Add it to your .env file."
            )
        if not settings.azure_openai_endpoint:
            raise RuntimeError(
                "AZURE_OPENAI_ENDPOINT is not set. Add it to your .env file."
            )
        _client = AsyncAzureOpenAI(
            api_key=settings.azure_openai_api_key,
            azure_endpoint=settings.azure_openai_endpoint,
            api_version=settings.azure_openai_api_version,
        )
    return _client


def _build_messages(
    history: list[dict],
    user_message: str,
    system_instruction: str | None = None,
) -> list[dict]:
    messages: list[dict] = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction})
    for turn in history:
        messages.append({"role": turn["role"], "content": turn["content"]})
    messages.append({"role": "user", "content": user_message})
    return messages


async def generate(
    prompt: str,
    *,
    system_instruction: str | None = None,
    model_name: str | None = None,
    temperature: float = 0.4,
    max_tokens: int = 8192,
) -> str:
    """Generate a single text response from Azure OpenAI."""
    client = _get_client()
    settings = get_settings()
    messages: list[dict] = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction})
    messages.append({"role": "user", "content": prompt})

    response = await client.chat.completions.create(
        model=model_name or settings.azure_openai_deployment,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    return response.choices[0].message.content or ""


async def generate_json(
    prompt: str,
    *,
    system_instruction: str | None = None,
    model_name: str | None = None,
    temperature: float = 0.2,
) -> Any:
    """Generate a JSON response from Azure OpenAI and parse it."""
    raw = await generate(
        prompt,
        system_instruction=system_instruction,
        model_name=model_name,
        temperature=temperature,
    )

    clean = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    clean = re.sub(r"\s*```$", "", clean)

    try:
        return json.loads(clean)
    except json.JSONDecodeError as exc:
        logger.warning(
            "Failed to parse Azure OpenAI JSON response: %s\nRaw: %s", exc, raw[:300]
        )
        raise ValueError(f"Azure OpenAI returned non-JSON content: {raw[:200]}") from exc


async def chat_turn(
    history: list[dict],
    user_message: str,
    *,
    system_instruction: str | None = None,
    model_name: str | None = None,
    temperature: float = 0.7,
) -> str:
    """Send a conversational turn using the provided history."""
    client = _get_client()
    settings = get_settings()
    messages = _build_messages(history, user_message, system_instruction)

    response = await client.chat.completions.create(
        model=model_name or settings.azure_openai_deployment,
        messages=messages,
        temperature=temperature,
    )
    return response.choices[0].message.content or ""


async def agent_chat_turn(
    history: list[dict],
    user_message: str,
    tool_executor: Any,
    *,
    system_instruction: str | None = None,
    model_name: str | None = None,
    temperature: float = 0.7,
    max_tool_calls: int = 10,
    on_event: Callable | None = None,
) -> tuple[str, list]:
    """Run an agentic chat turn: Azure OpenAI calls tools, we execute them, loop until text reply.

    Returns:
        (reply_text, list_of_AgentAction)
    """
    from apps.ai.models.chat import AgentAction, ChatEvent
    from apps.ai.services.agent_tools import get_agent_tools_openai

    client = _get_client()
    settings = get_settings()
    deployment = model_name or settings.azure_openai_deployment
    tools = get_agent_tools_openai()
    messages = _build_messages(history, user_message, system_instruction)
    actions: list[AgentAction] = []

    for _ in range(max_tool_calls + 1):
        response = await client.chat.completions.create(
            model=deployment,
            messages=messages,
            tools=tools,
            tool_choice="auto",
            temperature=temperature,
            max_tokens=8192,
        )

        choice = response.choices[0]
        msg = choice.message

        # Reconstruct assistant message dict for the next turn
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            assistant_msg["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in msg.tool_calls
            ]
        messages.append(assistant_msg)

        if not msg.tool_calls:
            return msg.content or "", actions

        # Execute every tool call in this turn
        for tool_call in msg.tool_calls:
            fn_name = tool_call.function.name
            try:
                fn_args = json.loads(tool_call.function.arguments)
            except json.JSONDecodeError:
                fn_args = {}

            if on_event:
                await on_event(ChatEvent(event_type="tool_start", tool_name=fn_name, args=fn_args))

            try:
                result = await tool_executor.execute(fn_name, fn_args)
                status = "error" if "error" in result else "success"
            except Exception as exc:
                result = {"error": str(exc)}
                status = "error"

            if on_event:
                await on_event(
                    ChatEvent(
                        event_type="tool_complete",
                        tool_name=fn_name,
                        args=fn_args,
                        result=result,
                        status=status,
                    )
                )

            actions.append(
                AgentAction(tool_name=fn_name, args=fn_args, result=result, status=status)
            )

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": json.dumps(result),
                }
            )

    # Fallback if max iterations reached without a final text reply
    return "Listo.", actions


async def embed_text(text: str) -> list[float]:
    """Generate an embedding vector using Azure OpenAI."""
    client = _get_client()
    settings = get_settings()

    kwargs: dict[str, Any] = {
        "input": text,
        "model": settings.azure_openai_embedding_deployment,
    }
    # dimensions is only supported by text-embedding-3-* models
    if "text-embedding-3" in settings.azure_openai_embedding_deployment:
        kwargs["dimensions"] = settings.embedding_dimension

    response = await client.embeddings.create(**kwargs)
    return list(response.data[0].embedding)
