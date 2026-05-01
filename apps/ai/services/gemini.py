"""Single Gemini client wrapper — used by all AI services."""

import logging
from collections.abc import Callable
from typing import Any  # noqa: F401 — used in agent_chat_turn signature

from google import genai
from google.genai import types

from core.config import get_settings
from apps.ai.services.tracing import traceable


def _coerce_args(val: Any) -> Any:
    """Recursively convert protobuf compound types (MapComposite, RepeatedComposite)
    into plain Python dicts/lists so they can be JSON-serialised by Strawberry."""
    if isinstance(val, (str, int, float, bool)) or val is None:
        return val
    if isinstance(val, dict):
        return {k: _coerce_args(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_coerce_args(v) for v in val]
    if hasattr(val, "items"):
        return {k: _coerce_args(v) for k, v in val.items()}
    if hasattr(val, "__iter__"):
        return [_coerce_args(v) for v in val]
    return val


logger = logging.getLogger(__name__)

_client: genai.Client | None = None


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        settings = get_settings()
        if not settings.gemini_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Add it to your .env file."
            )
        _client = genai.Client(api_key=settings.gemini_api_key)
    return _client


def ensure_genai_configured() -> None:
    """Initialise the Gemini client (called by embeddings and other services)."""
    _get_client()


async def generate(
    prompt: str,
    *,
    system_instruction: str | None = None,
    model_name: str | None = None,
    temperature: float = 0.4,
    max_tokens: int = 8192,
) -> str:
    """Generate a single text response from Gemini."""
    client = _get_client()
    settings = get_settings()
    response = await client.aio.models.generate_content(
        model=model_name or settings.ai_model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=temperature,
            max_output_tokens=max_tokens,
        ),
    )
    return response.text


async def generate_json(
    prompt: str,
    *,
    system_instruction: str | None = None,
    model_name: str | None = None,
    temperature: float = 0.2,
) -> Any:
    """Generate a JSON response from Gemini and parse it."""
    import json
    import re

    raw = await generate(
        prompt,
        system_instruction=system_instruction,
        model_name=model_name,
        temperature=temperature,
    )

    # Strip markdown code fences if present
    clean = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    clean = re.sub(r"\s*```$", "", clean)

    try:
        return json.loads(clean)
    except json.JSONDecodeError as exc:
        logger.warning("Failed to parse Gemini JSON response: %s\nRaw: %s", exc, raw[:300])
        raise ValueError(f"Gemini returned non-JSON content: {raw[:200]}") from exc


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

    gemini_history = [
        types.Content(
            role="model" if turn["role"] == "assistant" else turn["role"],
            parts=[types.Part(text=turn["content"])],
        )
        for turn in history
    ]

    chat = client.aio.chats.create(
        model=model_name or settings.ai_model_name,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=temperature,
        ),
        history=gemini_history,
    )
    response = await chat.send_message(user_message)
    return response.text


@traceable("agent_turn", run_type="chain")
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
    """Run an agentic chat turn: Gemini calls tools, we execute them, loop until text reply.

    Returns:
        (reply_text, list_of_AgentAction)
    """
    from apps.ai.models.chat import AgentAction
    from apps.ai.services.agent_tools import get_agent_tools

    client = _get_client()
    settings = get_settings()
    tools = tools_override if tools_override is not None else get_agent_tools()

    gemini_history = [
        types.Content(
            role="model" if turn["role"] == "assistant" else turn["role"],
            parts=[types.Part(text=turn["content"])],
        )
        for turn in history
    ]

    if force_tools:
        fn_calling_config = types.FunctionCallingConfig(
            mode=types.FunctionCallingConfigMode.ANY,
            allowed_function_names=force_tools,
        )
    else:
        fn_calling_config = types.FunctionCallingConfig(
            mode=types.FunctionCallingConfigMode.AUTO,
        )

    chat = client.aio.chats.create(
        model=model_name or settings.agent_model_name,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=temperature,
            max_output_tokens=8192,
            tools=tools,
            tool_config=types.ToolConfig(function_calling_config=fn_calling_config),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                disable=True,
            ),
        ),
        history=gemini_history,
    )

    # Build multimodal message parts if attachments are present
    if attachment_parts:
        message_to_send: Any = [
            types.Part(inline_data=types.Blob(mime_type=ap["mime_type"], data=ap["data"]))
            for ap in attachment_parts
        ] + [types.Part(text=user_message)]
    else:
        message_to_send = user_message

    response = await chat.send_message(message_to_send)
    actions: list[AgentAction] = []

    for iteration in range(max_tool_calls):
        fn_call = None
        try:
            for part in response.parts or []:
                if part.function_call and part.function_call.name:
                    fn_call = part.function_call
                    break
        except (AttributeError, ValueError, TypeError, IndexError):
            logger.warning("agent_chat_turn: error reading response parts at iteration %d", iteration)
            break

        if fn_call is None:
            if iteration == 0:
                try:
                    text_preview = (response.text or "")[:120]
                except Exception:
                    text_preview = "<unreadable>"
                logger.warning(
                    "agent_chat_turn: model returned NO tool call on first turn. "
                    "Text: %r — plan/tasks may NOT have been created in DB.",
                    text_preview,
                )
            break

        fn_name = fn_call.name
        fn_args = _coerce_args(dict(fn_call.args))

        if on_event:
            from apps.ai.models.chat import ChatEvent
            await on_event(ChatEvent(event_type="tool_start", tool_name=fn_name, args=fn_args))

        try:
            result = await tool_executor.execute(fn_name, fn_args)
            status = "error" if "error" in result else "success"
        except Exception as exc:
            result = {"error": str(exc)}
            status = "error"

        if on_event:
            await on_event(ChatEvent(
                event_type="tool_complete",
                tool_name=fn_name,
                args=fn_args,
                result=result,
                status=status,
            ))

        actions.append(
            AgentAction(tool_name=fn_name, args=fn_args, result=result, status=status)
        )

        fn_response = types.Part(
            function_response=types.FunctionResponse(
                name=fn_name,
                response={"result": result},
            )
        )
        response = await chat.send_message(fn_response)

    try:
        reply = response.text or "Listo."
    except (ValueError, AttributeError, TypeError, IndexError):
        reply = "Listo."

    return reply, actions
