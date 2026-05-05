"""Cron CLI — entrypoint for one-shot Cloud Run Jobs.

Usage:
    python -m apps.cron.main tick                   # drain due actions
    python -m apps.cron.main nightly-reflection     # deep reflection for active users

Designed to be invoked by Google Cloud Scheduler against a Cloud Run Job.
The container starts, runs one task, and exits. Neo4j connections are opened
and closed cleanly.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys

from core.db import connect, disconnect
from core.logging import setup_logging

from apps.cron.dispatcher import (
    classify_nodes,
    mentor_pulse,
    nightly_reflection,
    tick,
)

logger = logging.getLogger(__name__)


COMMANDS = {
    "tick": tick,
    "nightly-reflection": nightly_reflection,
    "classify-nodes": classify_nodes,
    "mentor-pulse": mentor_pulse,
}


async def _run(command: str) -> int:
    handler = COMMANDS.get(command)
    if not handler:
        print(
            f"Unknown command: {command}. Expected one of: {', '.join(COMMANDS)}",
            file=sys.stderr,
        )
        return 2

    await connect()
    try:
        result = await handler()
        # Stdout JSON is what Cloud Run Job logging captures — keep it concise.
        print(json.dumps(result, ensure_ascii=False, default=str))
        return 0
    except Exception:
        logger.exception("Cron command %s failed", command)
        return 1
    finally:
        await disconnect()


def main() -> None:
    setup_logging()
    if len(sys.argv) < 2:
        print("Usage: python -m apps.cron.main <command>", file=sys.stderr)
        sys.exit(2)
    command = sys.argv[1]
    sys.exit(asyncio.run(_run(command)))


if __name__ == "__main__":
    main()
