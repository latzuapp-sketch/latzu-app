"""Cron HTTP endpoints — secondary trigger path.

The PRIMARY way to run the cron is the standalone Cloud Run Job
(`python -m apps.cron.main tick`), which talks to Neo4j directly and lets the
API container scale to zero.

These HTTP endpoints exist as a fallback for environments where the API is
always up (local dev, single-VM deploys) and you want to ping it from the
outside on a schedule. Both call into apps.cron.dispatcher under the hood,
so the behavior is identical.

Auth: requires the `X-Cron-Secret` header to match settings.cron_secret.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Header, HTTPException

from apps.cron.dispatcher import nightly_reflection, tick
from core.config import get_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/cron", tags=["cron"])


def _check_secret(provided: str | None) -> None:
    settings = get_settings()
    expected = settings.cron_secret
    if not expected:
        # Refuse all calls when the secret isn't configured — fail closed.
        raise HTTPException(status_code=503, detail="Cron not configured")
    if not provided or provided != expected:
        raise HTTPException(status_code=403, detail="Forbidden")


@router.post("/tick")
async def tick_endpoint(
    x_cron_secret: str | None = Header(default=None, alias="X-Cron-Secret"),
):
    """Run one dispatch pass — sends due whatsapp/email notifications."""
    _check_secret(x_cron_secret)
    try:
        result = await tick()
    except Exception as exc:
        logger.exception("Cron tick failed: %s", exc)
        raise HTTPException(status_code=500, detail="Tick failed") from exc
    return result


@router.post("/nightly-reflection")
async def nightly_reflection_endpoint(
    x_cron_secret: str | None = Header(default=None, alias="X-Cron-Secret"),
):
    """Run a deep reflection cycle for users active in the last 14 days."""
    _check_secret(x_cron_secret)
    try:
        result = await nightly_reflection()
    except Exception as exc:
        logger.exception("Nightly reflection failed: %s", exc)
        raise HTTPException(status_code=500, detail="Nightly reflection failed") from exc
    return result
