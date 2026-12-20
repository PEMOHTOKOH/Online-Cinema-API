"""Cart, orders and Stripe payments.

Stripe is an external service, so every Stripe request runs while no database transaction is open.
Each flow reads what it needs in a short session, talks to Stripe, then re-checks the order in a short
write session before saving the result (optimistic concurrency).
"""

import hashlib
import logging
import os
from datetime import datetime, time, timedelta
from typing import Any

import stripe
from fastapi import HTTPException
from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session

from src.config.http import fail, money
from src.config.settings import base_url
from src.database.models import Cart, CartItem, Movie, Order, OrderItem, Payment, PaymentItem, User
from src.database.session import found, session_scope
from src.notifications.emails import enqueue_email
from src.schemas.commerce import OrderFilters, OrderStatus, PaymentFilters
from src.services.movies import WITH_CREDITS, columns, get_movie, movie_views

logger = logging.getLogger(__name__)


# Cart

def is_purchased(db: Session, user_id: int, movie_id: int | None, status: OrderStatus) -> bool:
    return bool(db.scalar(select(exists().where(
        OrderItem.order_id == Order.id, Order.user_id == user_id,
        OrderItem.movie_id == movie_id, Order.status == status,
    ))))


def _cart_movies(db: Session, user_id: int) -> list[Movie]:
    return list(db.scalars(
        select(Movie).options(*WITH_CREDITS)
        .join(CartItem, CartItem.movie_id == Movie.id).join(Cart, Cart.id == CartItem.cart_id)
        .where(Cart.user_id == user_id).order_by(CartItem.added_at, CartItem.id)
    ))


def cart_view(db: Session, user_id: int) -> list[dict[str, object]]:
    return movie_views(_cart_movies(db, user_id))


def admin_cart_view(db: Session, user_id: int) -> list[dict[str, object]]:
    found(db.get(User, user_id))
    return cart_view(db, user_id)


def _cart_id(db: Session, user_id: int) -> int:
    return found(db.scalar(select(Cart.id).where(Cart.user_id == user_id)), "Cart not found")


def add_to_cart(user_id: int, movie_id: int) -> None:
    with session_scope(write=True) as db:
        movie = get_movie(db, movie_id)
        if is_purchased(db, user_id, movie_id, "paid"):
            raise fail(409, "Movie already purchased")
        if not movie.available:
            raise fail(409, "Movie is unavailable")
        cart_id = _cart_id(db, user_id)
        if db.scalar(select(CartItem.id).where(CartItem.cart_id == cart_id, CartItem.movie_id == movie_id)) is None:
            db.add(CartItem(cart_id=cart_id, movie_id=movie_id))


def remove_from_cart(user_id: int, movie_id: int) -> None:
    with session_scope(write=True) as db:
        db.execute(delete(CartItem).where(CartItem.cart_id == _cart_id(db, user_id), CartItem.movie_id == movie_id))


def clear_cart(user_id: int) -> None:
    with session_scope(write=True) as db:
        db.execute(delete(CartItem).where(CartItem.cart_id == _cart_id(db, user_id)))


# Orders

def order_view(order: Order) -> dict[str, object]:
    return {"id": order.id, "user_id": order.user_id, "created_at": order.created_at,
            "status": order.status, "total_amount": money(order.total_amount),
            "refund_requested": bool(order.refund_requested),
            "items": [{**columns(item), "price_at_order": money(item.price_at_order)} for item in order.items]}


def payment_view(payment: Payment) -> dict[str, object]:
    return {**columns(payment), "amount": money(payment.amount),
            "items": [{**columns(item), "price_at_payment": money(item.price_at_payment)}
                      for item in payment.items]}


def _load_order(db: Session, order_id: int, user_id: int) -> Order:
    return found(db.scalar(select(Order).where(Order.id == order_id, Order.user_id == user_id)), "Order not found")


def order_details(db: Session, order_id: int, user_id: int) -> dict[str, object]:
    return order_view(_load_order(db, order_id, user_id))


def create_order(user_id: int) -> dict[str, object]:
    with session_scope(write=True) as db:
        items: list[Movie] = []
        excluded: list[dict[str, object]] = []
        for movie in _cart_movies(db, user_id):
            reason = None
            if not movie.available:
                reason = "unavailable"
            elif is_purchased(db, user_id, movie.id, "paid"):
                reason = "already purchased"
            elif is_purchased(db, user_id, movie.id, "pending"):
                reason = "already in a pending order"
            if reason:
                excluded.append({"movie_id": movie.id, "reason": reason})
            else:
                items.append(movie)
        if not items:
            raise HTTPException(409, {"message": "Cart has no eligible movies", "excluded": excluded})
        order = Order(user_id=user_id, total_amount=sum(movie.price for movie in items))
        order.items = [OrderItem(movie_id=movie.id, title=movie.name, price_at_order=movie.price)
                       for movie in items]
        db.add(order)
        db.flush()
        db.refresh(order)
        return {"order": order_view(order), "excluded": excluded}


def history(db: Session, model: type[Order] | type[Payment], filters: OrderFilters | PaymentFilters) -> list[Any]:
    query = select(model)
    if filters.user_id is not None:
        query = query.where(model.user_id == filters.user_id)
    if filters.status is not None:
        query = query.where(model.status == filters.status)
    if filters.from_date is not None:
        query = query.where(model.created_at >= datetime.combine(filters.from_date, time.min))
    if filters.to_date is not None:
        query = query.where(model.created_at < datetime.combine(filters.to_date + timedelta(days=1), time.min))
    if filters.before_id is not None:
        query = query.where(model.id < filters.before_id)
    return list(db.scalars(query.order_by(model.id.desc()).limit(100)))


def list_orders(db: Session, filters: OrderFilters) -> list[dict[str, object]]:
    return [order_view(order) for order in history(db, Order, filters)]


def list_payments(db: Session, filters: PaymentFilters) -> list[dict[str, object]]:
    return [payment_view(payment) for payment in history(db, Payment, filters)]


def purchased_movies(db: Session, user_id: int) -> list[dict[str, object]]:
    paid = exists().where(OrderItem.movie_id == Movie.id, OrderItem.order_id == Order.id,
                          Order.user_id == user_id, Order.status == "paid")
    return movie_views(db.scalars(select(Movie).options(*WITH_CREDITS).where(paid).order_by(Movie.id)))


def request_refund(user_id: int, order_id: int) -> None:
    with session_scope(write=True) as db:
        order = _load_order(db, order_id, user_id)
        if order.status != "paid":
            raise fail(409, "Only paid orders can be refunded")
        order.refund_requested = True


def _record_canceled(db: Session, order: Order, checkout_id: str, amount: int) -> None:
    if db.scalar(select(Payment.id).where(Payment.external_payment_id == checkout_id)) is None:
        db.add(Payment(user_id=order.user_id, order_id=order.id, status="canceled",
                       amount=amount, external_payment_id=checkout_id))


# Stripe calls (never inside a database transaction)

def stripe_key() -> str:
    key = os.getenv("STRIPE_SECRET_KEY")
    if not key:
        raise fail(503, "Stripe Checkout is not configured")
    return key


def _expire_checkout(checkout_id: str) -> None:
    key = stripe_key()
    session = stripe.checkout.Session.retrieve(checkout_id, api_key=key)
    if session.status == "complete":
        raise fail(409, "Payment submitted. Wait for confirmation")
    if session.status == "open":
        stripe.checkout.Session.expire(checkout_id, api_key=key)


def _expire_quietly(checkout_id: str) -> None:
    try:
        _expire_checkout(checkout_id)
    except (stripe.StripeError, HTTPException) as error:
        logger.warning("Could not expire Stripe session %s: %s", checkout_id, error)


def cancel_order(user_id: int, order_id: int) -> None:
    with session_scope() as db:
        order = _load_order(db, order_id, user_id)
        if order.status != "pending":
            raise fail(409, "Only pending orders can be canceled")
        checkout_id, amount = order.checkout_id, order.total_amount
    if checkout_id:
        _expire_checkout(checkout_id)
    with session_scope(write=True) as db:
        order = _load_order(db, order_id, user_id)
        if order.status != "pending" or order.checkout_id != checkout_id:
            raise fail(409, "Order changed while canceling. Check its status and retry")
        if checkout_id:
            _record_canceled(db, order, checkout_id, amount)
        order.status = "canceled"


def approve_refund(order_id: int) -> None:
    with session_scope() as db:
        payment_intent = found(db.scalar(
            select(Payment.external_payment_id).join(Order, Order.id == Payment.order_id)
            .where(Payment.order_id == order_id, Payment.status == "successful", Order.refund_requested.is_(True))
        ), "No paid order with a refund request")
    # The status change arrives with the charge.refunded webhook.
    stripe.Refund.create(payment_intent=payment_intent, api_key=stripe_key(),
                         idempotency_key=f"cinema-refund-{payment_intent}")


def _price_snapshot(db: Session, user_id: int, order: Order) -> list[tuple[int, int | None, str, int]]:
    rows = db.execute(
        select(OrderItem.id, OrderItem.movie_id, Movie.name, Movie.price, Movie.available)
        .outerjoin(Movie, Movie.id == OrderItem.movie_id).where(OrderItem.order_id == order.id).order_by(OrderItem.id)
    ).all()
    if not rows or any(not row.available or is_purchased(db, user_id, row.movie_id, "paid") for row in rows):
        raise fail(409, "A movie is no longer eligible. Cancel this order and create another")
    return [(row.id, row.movie_id, row.name, row.price) for row in rows]


def checkout(user_id: int, email: str, order_id: int, confirmed_total: str) -> dict[str, str]:
    # 1. Read the order and current prices.
    with session_scope() as db:
        order = _load_order(db, order_id, user_id)
        if order.status != "pending":
            raise fail(409, "Order is no longer pending")
        items = _price_snapshot(db, user_id, order)
        old_checkout, old_url, old_total = order.checkout_id, order.checkout_url, order.total_amount
        old_prices = [item.price_at_order for item in order.items]
    total = sum(price for *_, price in items)
    if confirmed_total != money(total):
        raise fail(409, f"Current total is {money(total)}. Confirm the updated amount")

    # 2. Talk to Stripe without holding a database transaction.
    if old_checkout:
        session = stripe.checkout.Session.retrieve(old_checkout, api_key=stripe_key())
        if session.status == "complete":
            raise fail(409, "Payment submitted. Wait for confirmation")
        if session.status == "open" and total == old_total and old_prices == [price for *_, price in items]:
            return {"checkout_url": str(old_url or session.url), "total_amount": money(total)}
        _expire_checkout(old_checkout)
    if total <= 0:
        raise fail(409, "Stripe Checkout requires a positive total")
    fingerprint = hashlib.sha256(repr([(item_id, price) for item_id, _, _, price in items]).encode()).hexdigest()
    created = stripe.checkout.Session.create(
        mode="payment", payment_method_types=["card"], customer_email=email,
        success_url=f"{base_url()}/checkout-result?order_id={order_id}",
        cancel_url=f"{base_url()}/checkout-result?order_id={order_id}&canceled=true",
        metadata={"order_id": str(order_id)},
        line_items=[{"quantity": 1, "price_data": {"currency": "usd", "unit_amount": price,
                     "product_data": {"name": name}}} for _, _, name, price in items],
        api_key=stripe_key(), idempotency_key=f"cinema-{order_id}-{old_checkout or 'initial'}-{fingerprint}",
    )

    # 3. Save the session only if the order did not change meanwhile.
    try:
        with session_scope(write=True) as db:
            order = _load_order(db, order_id, user_id)
            if order.status != "pending" or order.checkout_id != old_checkout:
                raise fail(409, "Order changed during checkout. Check the order and retry")
            if _price_snapshot(db, user_id, order) != items:
                raise fail(409, "Prices changed during checkout. Confirm the updated amount")
            if old_checkout:
                _record_canceled(db, order, old_checkout, old_total)
            prices = {item_id: price for item_id, _, _, price in items}
            for item in order.items:
                item.price_at_order = prices[item.id]
            order.total_amount, order.checkout_id, order.checkout_url = total, created.id, created.url
    except Exception:
        # Conflict or database error (e.g. "database is locked"): the transaction is closed here,
        # so the unused Stripe session is expired without holding a lock.
        _expire_quietly(created.id)
        raise
    return {"checkout_url": str(created.url), "total_amount": money(total)}


# Stripe webhooks (database only)

def settle_checkout(session: Any, event_type: str) -> None:
    with session_scope(write=True) as db:
        order = db.scalar(select(Order).where(Order.checkout_id == session.id))
        if order is None or order.status != "pending":
            return
        if event_type == "checkout.session.expired":
            _record_canceled(db, order, session.id, order.total_amount)
            return
        if session.payment_status != "paid":
            return
        if (session.amount_total != order.total_amount or session.currency != "usd"
                or session.metadata.get("order_id") != str(order.id) or not session.payment_intent):
            raise fail(400, "Payment does not match the order")
        payment = Payment(user_id=order.user_id, order_id=order.id, status="successful",
                          amount=session.amount_total, external_payment_id=session.payment_intent)
        payment.items = [PaymentItem(order_item_id=item.id, price_at_payment=item.price_at_order)
                         for item in order.items]
        db.add(payment)
        order.status = "paid"
        movie_ids = [item.movie_id for item in order.items]
        db.execute(delete(CartItem).where(
            CartItem.cart_id == select(Cart.id).where(Cart.user_id == order.user_id).scalar_subquery(),
            CartItem.movie_id.in_(movie_ids),
        ))
        email = db.scalar(select(User.email).where(User.id == order.user_id))
        if email:
            enqueue_email(db, email, "Online Cinema | payment confirmed",
                          f"Order #{order.id} paid: USD {money(order.total_amount)}.")


def reconcile_refund(charge: Any) -> None:
    if not charge.refunded:
        return
    with session_scope(write=True) as db:
        payment = db.scalar(select(Payment).where(
            Payment.external_payment_id == charge.payment_intent, Payment.status == "successful",
            Payment.amount == charge.amount_refunded,
        ))
        if payment is None:
            return
        payment.status = "refunded"
        order = db.get(Order, payment.order_id)
        if order:
            order.status, order.refund_requested = "canceled", False
