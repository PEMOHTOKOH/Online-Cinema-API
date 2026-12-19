import os
from typing import Annotated

import stripe
from fastapi import APIRouter, Header, Query, Request
from fastapi.concurrency import run_in_threadpool

from src.config.http import fail
from src.database.session import DB
from src.schemas.commerce import CheckoutRequest, OrderFilters, PaymentFilters
from src.security.token_manager import AuthUser, Moderator
from src.services import commerce as service

router = APIRouter(tags=["Commerce"])


@router.get("/cart")
def cart(user: AuthUser, db: DB):
    """List current cart items with movie prices and genres."""
    return service.cart_view(db, user.id)


@router.get("/admin/carts/{user_id}")
def admin_cart(user_id: int, _: Moderator, db: DB):
    """Inspect a user's cart for support."""
    return service.admin_cart_view(db, user_id)


@router.put("/cart/{movie_id}", status_code=204)
def add_cart(movie_id: int, user: AuthUser):
    """Add an available movie that has not already been purchased."""
    service.add_to_cart(user.id, movie_id)


@router.delete("/cart/{movie_id}", status_code=204)
def remove_cart(movie_id: int, user: AuthUser):
    """Remove a movie from the current cart."""
    service.remove_from_cart(user.id, movie_id)


@router.delete("/cart", status_code=204)
def clear_cart(user: AuthUser):
    """Remove every movie from the current cart."""
    service.clear_cart(user.id)


@router.post("/orders", status_code=201)
def create_order(user: AuthUser):
    """Create a pending order from eligible cart items and report exclusions."""
    return service.create_order(user.id)


@router.get("/orders")
def orders(user: AuthUser, db: DB, before_id: int | None = None):
    """View personal orders and their line items."""
    return service.list_orders(db, OrderFilters(user_id=user.id, before_id=before_id))


@router.get("/orders/{order_id}")
def order_details(order_id: int, user: AuthUser, db: DB):
    """Get the current state and details of a personal order."""
    return service.order_details(db, order_id, user.id)


@router.get("/admin/orders")
def all_orders(filters: Annotated[OrderFilters, Query()], _: Moderator, db: DB):
    """Filter all orders by customer, date, or status."""
    return service.list_orders(db, filters)


@router.get("/purchased")
def purchased(user: AuthUser, db: DB):
    """List movies in successfully paid orders."""
    return service.purchased_movies(db, user.id)


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, user: AuthUser):
    """Cancel a pending order after invalidating its Stripe Checkout link."""
    service.cancel_order(user.id, order_id)
    return {"status": "canceled"}


@router.post("/orders/{order_id}/refund-request", status_code=202)
def refund_request(order_id: int, user: AuthUser):
    """Flag a paid order for moderator refund review."""
    service.request_refund(user.id, order_id)
    return {"refund_requested": True}


@router.post("/admin/orders/{order_id}/refund", status_code=202)
def approve_refund(order_id: int, _: Moderator):
    """Submit an approved full refund to Stripe."""
    service.approve_refund(order_id)
    return {"message": "Refund submitted"}


@router.post("/orders/{order_id}/checkout")
def checkout(order_id: int, body: CheckoutRequest, user: AuthUser):
    """Confirm current prices and receive the Stripe-hosted card payment URL."""
    return service.checkout(user.id, user.email, order_id, body.total_amount)


@router.post("/payments/stripe/webhook")
async def stripe_webhook(request: Request, stripe_signature: Annotated[str, Header()]):
    """Validate Stripe's signature before recording payment, expiration, or full refund."""
    secret = os.getenv("STRIPE_WEBHOOK_SECRET")
    if not secret:
        raise fail(503, "Stripe webhook is not configured")
    try:
        event = stripe.Webhook.construct_event(await request.body(), stripe_signature, secret)
    except (ValueError, stripe.SignatureVerificationError) as error:
        raise fail(400, "Invalid Stripe webhook") from error
    if event.type in {"checkout.session.completed", "checkout.session.expired"}:
        await run_in_threadpool(service.settle_checkout, event.data.object, event.type)
    elif event.type == "charge.refunded":
        await run_in_threadpool(service.reconcile_refund, event.data.object)
    return {"received": True}


@router.get("/payments")
def payments(user: AuthUser, db: DB, before_id: int | None = None):
    """View personal Stripe payment and refund history."""
    return service.list_payments(db, PaymentFilters(user_id=user.id, before_id=before_id))


@router.get("/admin/payments")
def all_payments(filters: Annotated[PaymentFilters, Query()], _: Moderator, db: DB):
    """Filter payment history by customer, date, or status."""
    return service.list_payments(db, filters)
