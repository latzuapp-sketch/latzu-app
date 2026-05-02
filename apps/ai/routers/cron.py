"""Cron endpoints — externally triggered by Google Cloud Scheduler.

Two endpoints:
  • POST /api/cron/tick                — drain due notifications (every minute)
  • POST /api/cron/nightly-reflection  — deep reflection per active user (daily)

Both require the X-Cron-Secret header to match settings.cron_secret. The
secret is set in env (also configured in the Cloud Scheduler job header).

The "tick" endpoint duplicates what the in-process notification poller does
on its 60-second loop. Cloud Scheduler is the safety net: even if the worker
process is restarted, frozen, or scaled down, scheduled events still fire.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Header, HTTPException, Request

from apps.ai.services.notification_poller import _deliver_due_actions
from core.config import get_settings
from core.db import run_query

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
async def tick(
    request: Request,
    x_cron_secret: str | None = Header(default=None, alias="X-Cron-Secret"),
):
    """Drain pending agent actions whose deliver_at <= now.

    Called every minute by Cloud Scheduler. Idempotent — actions are flipped
    to 'delivered' so they aren't re-emitted by the in-process poller either.
    """
    _check_secret(x_cron_secret)

    sio = getattr(request.app.state, "sio", None)
    if sio is None:
        # Fall back to importing the app-level Socket.IO server. The cron
        # endpoint is mounted on the FastAPI sub-app, but `sio` lives in main.
        from apps.main import sio as main_sio
        sio = main_sio

    started = datetime.now(UTC).isoformat()
    try:
        await _deliver_due_actions(sio)
    except Exception as exc:
        logger.exception("Cron tick failed: %s", exc)
        raise HTTPException(status_code=500, detail="Tick failed") from exc

    return {"ok": True, "ran_at": started}


@router.post("/nightly-reflection")
async def nightly_reflection(
    x_cron_secret: str | None = Header(default=None, alias="X-Cron-Secret"),
):
    """Trigger a deep reflection for users active in the last 14 days.

    Called once a day by Cloud Scheduler (typical cadence: 03:00 UTC).
    Limited to recently-active users so the LLM cost stays bounded.
    """
    _check_secret(x_cron_secret)

    rows = await run_query(
        """
        MATCH (u:User)
        OPTIONAL MATCH (u)-[:HAS_INTERACTION]->(i:InteractionEvent)
        WITH u, max(i.timestamp) AS last_seen
        WHERE last_seen IS NOT NULL
          AND last_seen >= datetime() - duration({days: 14})
        RETURN u.id AS user_id
        LIMIT 200
        """,
        {},
    )

    if not rows:
        # Fallback: any user with a UserContext / UserModel node — those are
        # the agent-known users.
        rows = await run_query(
            """
            MATCH (u:UserModel)
            RETURN u.user_id AS user_id
            LIMIT 200
            """,
            {},
        )

    user_ids = [r["user_id"] for r in rows if r.get("user_id")]
    triggered = 0
    failures = 0

    if user_ids:
        from apps.ai.services.organizer import run_reflection_cycle
        for uid in user_ids:
            try:
                await run_reflection_cycle(uid, depth="deep")
                triggered += 1
            except Exception as exc:
                logger.warning("Nightly reflection failed for %s: %s", uid, exc)
                failures += 1

    logger.info("Nightly reflection ran: triggered=%d failures=%d", triggered, failures)
    return {"ok": True, "users": len(user_ids), "triggered": triggered, "failures": failures}
