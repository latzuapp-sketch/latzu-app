"""
Stripe billing REST endpoints.

POST /api/billing/checkout  — Create Checkout Session
POST /api/billing/portal    — Create Customer Portal session
POST /api/billing/webhook   — Stripe webhook (raw body, signature verified)
"""

import logging

import stripe
from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from apps.api.services.billing import (
    create_checkout_session,
    create_portal_session,
    handle_checkout_completed,
    handle_subscription_deleted,
    handle_subscription_updated,
)
from core.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/api/billing", tags=["billing"])


# ─── Models ───────────────────────────────────────────────────────────────────


class CheckoutRequest(BaseModel):
    user_id: str
    price_id: str
    success_url: str | None = None
    cancel_url: str | None = None


class PortalRequest(BaseModel):
    user_id: str
    return_url: str | None = None


# ─── Routes ───────────────────────────────────────────────────────────────────


@router.post("/checkout")
async def create_checkout(body: CheckoutRequest):
    if not settings.stripe_api_key:
        raise HTTPException(status_code=503, detail="Stripe not configured")

    success_url = body.success_url or f"{settings.app_url}/settings?billing=success"
    cancel_url = body.cancel_url or f"{settings.app_url}/settings?billing=cancel"

    try:
        url = await create_checkout_session(
            user_id=body.user_id,
            price_id=body.price_id,
            success_url=success_url,
            cancel_url=cancel_url,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except stripe.StripeError as e:
        logger.error("Stripe error creating checkout: %s", e)
        raise HTTPException(status_code=502, detail="Error al crear sesión de pago")

    return {"url": url}


@router.post("/portal")
async def create_portal(body: PortalRequest):
    if not settings.stripe_api_key:
        raise HTTPException(status_code=503, detail="Stripe not configured")

    return_url = body.return_url or f"{settings.app_url}/settings"

    try:
        url = await create_portal_session(user_id=body.user_id, return_url=return_url)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except stripe.StripeError as e:
        logger.error("Stripe error creating portal: %s", e)
        raise HTTPException(status_code=502, detail="Error al abrir portal de facturación")

    return {"url": url}


@router.post("/webhook", status_code=status.HTTP_200_OK)
async def stripe_webhook(request: Request):
    """Stripe sends signed events here. Must use raw body for signature verification."""
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature", "")

    if not settings.stripe_webhook_secret:
        logger.warning("Webhook secret not set — skipping signature verification")
        event = stripe.Event.construct_from(
            await request.json(), stripe.api_key
        )
    else:
        try:
            event = stripe.Webhook.construct_event(
                payload, sig_header, settings.stripe_webhook_secret
            )
        except stripe.SignatureVerificationError:
            logger.warning("Invalid Stripe webhook signature")
            raise HTTPException(status_code=400, detail="Invalid signature")

    event_type: str = event["type"]
    data = event["data"]["object"]

    logger.info("Stripe webhook received: %s", event_type)

    if event_type == "checkout.session.completed":
        await handle_checkout_completed(data)
    elif event_type in ("customer.subscription.updated", "customer.subscription.created"):
        await handle_subscription_updated(data)
    elif event_type == "customer.subscription.deleted":
        await handle_subscription_deleted(data)

    return {"received": True}
