"""Stripe billing service — customer management, checkout sessions, webhooks."""

import logging
from datetime import UTC, datetime
from typing import Optional

import stripe

from core.config import get_settings
from core.db import run_query, run_write

logger = logging.getLogger(__name__)

settings = get_settings()
stripe.api_key = settings.stripe_api_key


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ─── Neo4j helpers ────────────────────────────────────────────────────────────


async def get_user_billing(user_id: str) -> Optional[dict]:
    rows = await run_query(
        "MATCH (u:User {id: $id}) "
        "RETURN u.stripe_customer_id AS stripe_customer_id, "
        "       u.subscription_id AS subscription_id, "
        "       u.subscription_status AS subscription_status, "
        "       u.plan AS plan, "
        "       u.current_period_end AS current_period_end, "
        "       u.email AS email, u.name AS name",
        {"id": user_id},
    )
    return rows[0] if rows else None


async def set_user_billing(
    user_id: str,
    *,
    stripe_customer_id: Optional[str] = None,
    subscription_id: Optional[str] = None,
    subscription_status: Optional[str] = None,
    plan: Optional[str] = None,
    current_period_end: Optional[str] = None,
) -> None:
    sets = ["u.updated_at = $now"]
    params: dict = {"id": user_id, "now": _now()}

    if stripe_customer_id is not None:
        sets.append("u.stripe_customer_id = $stripe_customer_id")
        params["stripe_customer_id"] = stripe_customer_id
    if subscription_id is not None:
        sets.append("u.subscription_id = $subscription_id")
        params["subscription_id"] = subscription_id
    if subscription_status is not None:
        sets.append("u.subscription_status = $subscription_status")
        params["subscription_status"] = subscription_status
    if plan is not None:
        sets.append("u.plan = $plan")
        params["plan"] = plan
    if current_period_end is not None:
        sets.append("u.current_period_end = $current_period_end")
        params["current_period_end"] = current_period_end

    await run_write(
        f"MATCH (u:User {{id: $id}}) SET {', '.join(sets)}",
        params,
    )


# ─── Stripe helpers ───────────────────────────────────────────────────────────


async def get_or_create_customer(user_id: str) -> str:
    """Return existing Stripe customer ID, creating one if needed."""
    billing = await get_user_billing(user_id)
    if not billing:
        raise ValueError(f"User {user_id} not found")

    if billing.get("stripe_customer_id"):
        return billing["stripe_customer_id"]

    customer = stripe.Customer.create(
        email=billing["email"],
        name=billing.get("name") or "",
        metadata={"user_id": user_id},
    )
    await set_user_billing(user_id, stripe_customer_id=customer.id)
    logger.info("Created Stripe customer %s for user %s", customer.id, user_id)
    return customer.id


async def create_checkout_session(
    user_id: str,
    price_id: str,
    success_url: str,
    cancel_url: str,
) -> str:
    """Create a Stripe Checkout Session and return its URL."""
    customer_id = await get_or_create_customer(user_id)

    session = stripe.checkout.Session.create(
        customer=customer_id,
        payment_method_types=["card"],
        line_items=[{"price": price_id, "quantity": 1}],
        mode="subscription",
        success_url=success_url,
        cancel_url=cancel_url,
        metadata={"user_id": user_id},
        subscription_data={"metadata": {"user_id": user_id}},
        allow_promotion_codes=True,
    )
    logger.info("Created checkout session %s for user %s", session.id, user_id)
    return session.url  # type: ignore[return-value]


async def create_portal_session(user_id: str, return_url: str) -> str:
    """Create a Stripe Customer Portal session and return its URL."""
    customer_id = await get_or_create_customer(user_id)
    session = stripe.billing_portal.Session.create(
        customer=customer_id,
        return_url=return_url,
    )
    return session.url


# ─── Webhook event handlers ───────────────────────────────────────────────────


def _plan_from_price(price_id: str) -> str:
    s = get_settings()
    if price_id in (s.stripe_price_pro_monthly, s.stripe_price_pro_yearly):
        return "pro"
    return "free"


async def handle_checkout_completed(session: dict) -> None:
    user_id = (session.get("metadata") or {}).get("user_id")
    if not user_id:
        return
    sub_id = session.get("subscription")
    if not sub_id:
        return
    sub = stripe.Subscription.retrieve(sub_id)
    price_id = sub["items"]["data"][0]["price"]["id"]
    period_end = datetime.fromtimestamp(sub["current_period_end"], UTC).isoformat()
    await set_user_billing(
        user_id,
        subscription_id=sub_id,
        subscription_status=sub["status"],
        plan=_plan_from_price(price_id),
        current_period_end=period_end,
    )
    logger.info("Subscription activated for user %s plan=%s", user_id, _plan_from_price(price_id))


async def handle_subscription_updated(sub: dict) -> None:
    user_id = (sub.get("metadata") or {}).get("user_id")
    if not user_id:
        # Fall back: look up by stripe_customer_id
        rows = await run_query(
            "MATCH (u:User {stripe_customer_id: $cid}) RETURN u.id AS id",
            {"cid": sub["customer"]},
        )
        user_id = rows[0]["id"] if rows else None
    if not user_id:
        logger.warning("No user_id found for subscription %s", sub["id"])
        return

    price_id = sub["items"]["data"][0]["price"]["id"]
    period_end = datetime.fromtimestamp(sub["current_period_end"], UTC).isoformat()
    status = sub["status"]
    plan = _plan_from_price(price_id) if status == "active" else "free"

    await set_user_billing(
        user_id,
        subscription_id=sub["id"],
        subscription_status=status,
        plan=plan,
        current_period_end=period_end,
    )
    logger.info("Subscription updated for user %s status=%s plan=%s", user_id, status, plan)


async def handle_subscription_deleted(sub: dict) -> None:
    rows = await run_query(
        "MATCH (u:User {stripe_customer_id: $cid}) RETURN u.id AS id",
        {"cid": sub["customer"]},
    )
    if not rows:
        return
    user_id = rows[0]["id"]
    await set_user_billing(
        user_id,
        subscription_status="canceled",
        plan="free",
        current_period_end=None,
    )
    logger.info("Subscription canceled for user %s", user_id)
