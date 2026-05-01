"""LangSmith tracing — optional observability layer.

Set LANGCHAIN_API_KEY + LANGCHAIN_TRACING_V2=true in .env to enable.
When disabled, all decorators are no-ops so zero runtime overhead.
"""

import functools
import logging
import os
from typing import Any, Callable

logger = logging.getLogger(__name__)

_enabled: bool = False


def setup_tracing() -> None:
    """Call once at app startup to configure LangSmith from settings."""
    from core.config import get_settings
    settings = get_settings()

    if not settings.langchain_api_key:
        return

    # LangSmith reads these from env vars
    os.environ["LANGCHAIN_API_KEY"] = settings.langchain_api_key
    os.environ["LANGCHAIN_TRACING_V2"] = settings.langchain_tracing_v2
    os.environ["LANGCHAIN_PROJECT"] = settings.langchain_project

    if settings.langchain_tracing_v2.lower() == "true":
        global _enabled
        _enabled = True
        logger.info("LangSmith tracing enabled → project: %s", settings.langchain_project)


def is_enabled() -> bool:
    return _enabled


def traceable(name: str | None = None, run_type: str = "chain", **trace_kwargs: Any):
    """Decorator that wraps a function in a LangSmith trace when enabled.

    When LangSmith is disabled the function runs unchanged — no overhead.

    Usage:
        @traceable("agent_turn")
        async def my_fn(x): ...
    """
    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            if not _enabled:
                return await fn(*args, **kwargs)
            try:
                from langsmith import traceable as _ls_traceable
                traced = _ls_traceable(
                    name=name or fn.__name__,
                    run_type=run_type,
                    **trace_kwargs,
                )(fn)
                return await traced(*args, **kwargs)
            except Exception:
                # Never let tracing break the app
                return await fn(*args, **kwargs)

        @functools.wraps(fn)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            if not _enabled:
                return fn(*args, **kwargs)
            try:
                from langsmith import traceable as _ls_traceable
                traced = _ls_traceable(
                    name=name or fn.__name__,
                    run_type=run_type,
                    **trace_kwargs,
                )(fn)
                return traced(*args, **kwargs)
            except Exception:
                return fn(*args, **kwargs)

        import asyncio
        if asyncio.iscoroutinefunction(fn):
            return async_wrapper
        return sync_wrapper

    return decorator
