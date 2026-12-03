import os
import sqlite3
from typing import Annotated, Literal

import stripe
from fastapi import APIRouter, Header, Query, Request
from fastapi.concurrency import run_in_threadpool

from ..config.http import fail, money
from ..config.settings import base_url
from ..database.session_sqlite import DB, connect, found
from ..notifications.emails import outbox
from ..schemas.commerce import CheckoutRequest, OrderFilters, OrderStatus, PaymentFilters
from ..security.token_manager import Moderator, User
from .movies import find_movie, serialize_movie

router = APIRouter(tags=["Commerce"])


def purchase(db: sqlite3.Connection, user_id: int, movie_id: int, status: OrderStatus) -> bool:
    return db.execute(
        """SELECT 1 FROM order_items i JOIN orders o ON o.id=i.order_id
           WHERE o.user_id=? AND i.movie_id=? AND o.status=?""", (user_id, movie_id, status)
    ).fetchone() is not None


def cart_rows(db: sqlite3.Connection, user_id: int):
    return db.execute(
        """SELECT m.* FROM cart_items i JOIN carts c ON c.id=i.cart_id
           JOIN movies m ON m.id=i.movie_id WHERE c.user_id=? ORDER BY i.added_at,i.id""", (user_id,)
    )


@router.get("/cart")
def cart(user: User, db: DB):
    """List current cart items with movie prices and genres."""
    return [serialize_movie(db, row) for row in cart_rows(db, user["id"])]


@router.get("/admin/carts/{user_id}")
def admin_cart(user_id: int, _: Moderator, db: DB):
    """Inspect a user's cart for support."""
    found(db.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone())
    return [serialize_movie(db, row) for row in cart_rows(db, user_id)]


@router.put("/cart/{movie_id}", status_code=204)
def add_cart(movie_id: int, user: User):
    """Add an available movie that has not already been purchased."""
    with connect(write=True) as db:
        movie = find_movie(db, movie_id)
        if purchase(db, user["id"], movie_id, "paid"):
            raise fail(409, "Movie already purchased")
        if not movie["available"]:
            raise fail(409, "Movie is unavailable")
        db.execute(
            "INSERT OR IGNORE INTO cart_items(cart_id,movie_id) SELECT id,? FROM carts WHERE user_id=?",
            (movie_id, user["id"]),
        )


@router.delete("/cart/{movie_id}", status_code=204)
def remove_cart(movie_id: int, user: User):
    """Remove a movie from the current cart."""
    with connect(write=True) as db:
        db.execute("DELETE FROM cart_items WHERE cart_id=(SELECT id FROM carts WHERE user_id=?) AND movie_id=?",
                   (user["id"], movie_id))


@router.delete("/cart", status_code=204)
def clear_cart(user: User):
    """Remove every movie from the current cart."""
    with connect(write=True) as db:
        db.execute("DELETE FROM cart_items WHERE cart_id=(SELECT id FROM carts WHERE user_id=?)", (user["id"],))


def order_view(db: sqlite3.Connection, order: sqlite3.Row):
    items = db.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (order["id"],))
    return {"id": order["id"], "user_id": order["user_id"], "created_at": order["created_at"],
            "status": order["status"], "total_amount": money(order["total_amount"]),
            "refund_requested": bool(order["refund_requested"]),
            "items": [{**dict(row), "price_at_order": money(row["price_at_order"])} for row in items]}


def load_order(db: sqlite3.Connection, order_id: int, user_id: int):
    return found(db.execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, user_id)).fetchone(),
                 "Order not found")


@router.post("/orders", status_code=201)
def create_order(user: User):
    """Create a pending order from eligible cart items and report exclusions."""
    with connect(write=True) as db:
        items = []
        excluded = []
        for row in cart_rows(db, user["id"]):
            movie_id = row["id"]
            reason = None
            if not row["available"]:
                reason = "unavailable"
            elif purchase(db, user["id"], movie_id, "paid"):
                reason = "already purchased"
            elif purchase(db, user["id"], movie_id, "pending"):
                reason = "already in a pending order"
            if reason:
                excluded.append({"movie_id": movie_id, "reason": reason})
            else:
                items.append(row)
        if not items:
            from fastapi import HTTPException

            raise HTTPException(409, {"message": "Cart has no eligible movies", "excluded": excluded})
        total = sum(row["price"] for row in items)
        order = db.execute("INSERT INTO orders(user_id,total_amount) VALUES (?,?) RETURNING *",
                           (user["id"], total)).fetchone()
        db.executemany("INSERT INTO order_items(order_id,movie_id,title,price_at_order) VALUES (?,?,?,?)",
                       [(order["id"], row["id"], row["name"], row["price"]) for row in items])
        return {"order": order_view(db, order), "excluded": excluded}


def history(db: sqlite3.Connection, table: Literal["orders", "payments"],
            filters: OrderFilters | PaymentFilters):
    return db.execute(
        f"""SELECT * FROM {table} WHERE (? IS NULL OR user_id=?) AND (? IS NULL OR status=?)
            AND (? IS NULL OR date(created_at)>=?) AND (? IS NULL OR date(created_at)<=?)
            AND (? IS NULL OR id<?) ORDER BY id DESC LIMIT 100""",
        (filters.user_id, filters.user_id, filters.status, filters.status,
         filters.from_date, filters.from_date, filters.to_date, filters.to_date,
         filters.before_id, filters.before_id),
    )


@router.get("/orders")
def orders(user: User, db: DB, before_id: int | None = None):
    """View personal orders and their line items."""
    rows = history(db, "orders", OrderFilters(user_id=user["id"], before_id=before_id))
    return [order_view(db, row) for row in rows]


@router.get("/orders/{order_id}")
def order_details(order_id: int, user: User, db: DB):
    """Get the current state and details of a personal order."""
    return order_view(db, load_order(db, order_id, user["id"]))


@router.get("/admin/orders")
def all_orders(filters: Annotated[OrderFilters, Query()], _: Moderator, db: DB):
    """Filter all orders by customer, date, or status."""
    return [order_view(db, row) for row in history(db, "orders", filters)]


@router.get("/purchased")
def purchased(user: User, db: DB):
    """List movies in successfully paid orders."""
    rows = db.execute(
        """SELECT DISTINCT m.* FROM movies m JOIN order_items i ON i.movie_id=m.id
           JOIN orders o ON o.id=i.order_id WHERE o.user_id=? AND o.status='paid' ORDER BY m.id""", (user["id"],)
    )
    return [serialize_movie(db, row) for row in rows]


def stripe_key() -> str:
    key = os.getenv("STRIPE_SECRET_KEY")
    if not key:
        raise fail(503, "Stripe Checkout is not configured")
    return key


def expire_checkout(checkout_id: str) -> None:
    key = stripe_key()
    session = stripe.checkout.Session.retrieve(checkout_id, api_key=key)
    if session.status == "complete":
        raise fail(409, "Payment submitted. Wait for confirmation")
    if session.status == "open":
        stripe.checkout.Session.expire(checkout_id, api_key=key)


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, user: User):
    """Cancel a pending order after invalidating its Stripe Checkout link."""
    with connect(write=True) as db:
        order = load_order(db, order_id, user["id"])
        if order["status"] != "pending":
            raise fail(409, "Only pending orders can be canceled")
        if order["checkout_id"]:
            expire_checkout(order["checkout_id"])
            record_canceled(db, order)
        db.execute("UPDATE orders SET status='canceled' WHERE id=?", (order_id,))
    return {"status": "canceled"}


@router.post("/orders/{order_id}/refund-request", status_code=202)
def refund_request(order_id: int, user: User):
    """Flag a paid order for moderator refund review."""
    with connect(write=True) as db:
        order = load_order(db, order_id, user["id"])
        if order["status"] != "paid":
            raise fail(409, "Only paid orders can be refunded")
        db.execute("UPDATE orders SET refund_requested=1 WHERE id=?", (order_id,))
    return {"refund_requested": True}


@router.post("/admin/orders/{order_id}/refund", status_code=202)
def approve_refund(order_id: int, _: Moderator):
    """Submit an approved full refund to Stripe."""
    with connect(write=True) as db:
        payment = found(db.execute(
            """SELECT p.external_payment_id FROM payments p JOIN orders o ON o.id=p.order_id
               WHERE p.order_id=? AND p.status='successful' AND o.refund_requested=1""", (order_id,)
        ).fetchone(), "No paid order with a refund request")
        stripe.Refund.create(payment_intent=payment["external_payment_id"], api_key=stripe_key(),
                             idempotency_key=f"cinema-refund-{payment['external_payment_id']}")
    return {"message": "Refund submitted"}


@router.post("/orders/{order_id}/checkout")
def checkout(order_id: int, body: CheckoutRequest, user: User):
    """Confirm current prices and receive the Stripe-hosted card payment URL."""
    with connect(write=True) as db:
        order = load_order(db, order_id, user["id"])
        if order["status"] != "pending":
            raise fail(409, "Order is no longer pending")
        rows = list(db.execute(
            """SELECT i.id,i.movie_id,m.name,m.price,m.available FROM order_items i
               LEFT JOIN movies m ON i.movie_id=m.id WHERE i.order_id=? ORDER BY i.id""", (order_id,)
        ))
        if not rows or any(not row["available"] or purchase(db, user["id"], row["movie_id"], "paid") for row in rows):
            raise fail(409, "A movie is no longer eligible. Cancel this order and create another")
        total = sum(row["price"] for row in rows)
        if body.total_amount != money(total):
            raise fail(409, f"Current total is {money(total)}. Confirm the updated amount")
        if order["checkout_id"]:
            session = stripe.checkout.Session.retrieve(order["checkout_id"], api_key=stripe_key())
            if session.status == "complete":
                raise fail(409, "Payment submitted. Wait for confirmation")
            if session.status == "open" and total == order["total_amount"]:
                old_prices = [row[0] for row in db.execute(
                    "SELECT price_at_order FROM order_items WHERE order_id=? ORDER BY id", (order_id,)
                )]
                if old_prices == [row["price"] for row in rows]:
                    return {"checkout_url": order["checkout_url"], "total_amount": money(total)}
            expire_checkout(order["checkout_id"])
            record_canceled(db, order)
        if total <= 0:
            raise fail(409, "Stripe Checkout requires a positive total")
        import hashlib

        fingerprint = hashlib.sha256(repr([(row["id"], row["price"]) for row in rows]).encode()).hexdigest()
        prior_session = order["checkout_id"] or "initial"
        session = stripe.checkout.Session.create(
            mode="payment", payment_method_types=["card"], customer_email=user["email"],
            success_url=f"{base_url()}/checkout-result?order_id={order_id}",
            cancel_url=f"{base_url()}/checkout-result?order_id={order_id}&canceled=true",
            metadata={"order_id": str(order_id)},
            line_items=[{"quantity": 1, "price_data": {"currency": "usd", "unit_amount": row["price"],
                         "product_data": {"name": row["name"]}}} for row in rows],
            api_key=stripe_key(), idempotency_key=f"cinema-{order_id}-{prior_session}-{fingerprint}",
        )
        db.executemany("UPDATE order_items SET price_at_order=? WHERE id=?",
                       [(row["price"], row["id"]) for row in rows])
        db.execute("UPDATE orders SET total_amount=?,checkout_id=?,checkout_url=? WHERE id=?",
                   (total, session.id, session.url, order_id))
        return {"checkout_url": session.url, "total_amount": money(total)}


def record_canceled(db: sqlite3.Connection, order: sqlite3.Row) -> None:
    db.execute(
        """INSERT OR IGNORE INTO payments(user_id,order_id,status,amount,external_payment_id)
           VALUES (?,?,'canceled',?,?)""", (order["user_id"], order["id"], order["total_amount"], order["checkout_id"])
    )


def settle_checkout(session, event_type: str) -> None:
    with connect(write=True) as db:
        order = db.execute("SELECT * FROM orders WHERE checkout_id=?", (session.id,)).fetchone()
        if order is None or order["status"] != "pending":
            return
        if event_type == "checkout.session.expired":
            record_canceled(db, order)
            return
        if session.payment_status != "paid":
            return
        if (session.amount_total != order["total_amount"] or session.currency != "usd"
                or session.metadata.get("order_id") != str(order["id"]) or not session.payment_intent):
            raise fail(400, "Payment does not match the order")
        payment = db.execute(
            """INSERT INTO payments(user_id,order_id,status,amount,external_payment_id)
               VALUES (?,?,'successful',?,?) RETURNING id""",
            (order["user_id"], order["id"], session.amount_total, session.payment_intent),
        ).fetchone()
        db.execute(
            """INSERT INTO payment_items(payment_id,order_item_id,price_at_payment)
               SELECT ?,id,price_at_order FROM order_items WHERE order_id=?""", (payment["id"], order["id"])
        )
        db.execute("UPDATE orders SET status='paid' WHERE id=?", (order["id"],))
        db.execute(
            """DELETE FROM cart_items WHERE cart_id=(SELECT id FROM carts WHERE user_id=?)
               AND movie_id IN (SELECT movie_id FROM order_items WHERE order_id=?)""",
            (order["user_id"], order["id"]),
        )
        email = db.execute("SELECT email FROM users WHERE id=?", (order["user_id"],)).fetchone()["email"]
        outbox(db, email, "Online Cinema | payment confirmed",
               f"Order #{order['id']} paid: USD {money(order['total_amount'])}.")


def reconcile_refund(charge) -> None:
    if not charge.refunded:
        return
    with connect(write=True) as db:
        payment = db.execute(
            """UPDATE payments SET status='refunded' WHERE external_payment_id=? AND status='successful'
               AND amount=? RETURNING order_id""", (charge.payment_intent, charge.amount_refunded)
        ).fetchone()
        if payment:
            db.execute("UPDATE orders SET status='canceled',refund_requested=0 WHERE id=?", (payment["order_id"],))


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
        await run_in_threadpool(settle_checkout, event.data.object, event.type)
    elif event.type == "charge.refunded":
        await run_in_threadpool(reconcile_refund, event.data.object)
    return {"received": True}


def payment_view(db: sqlite3.Connection, row: sqlite3.Row):
    items = db.execute("SELECT * FROM payment_items WHERE payment_id=? ORDER BY id", (row["id"],))
    return {**dict(row), "amount": money(row["amount"]),
            "items": [{**dict(item), "price_at_payment": money(item["price_at_payment"])} for item in items]}


@router.get("/payments")
def payments(user: User, db: DB, before_id: int | None = None):
    """View personal Stripe payment and refund history."""
    rows = history(db, "payments", PaymentFilters(user_id=user["id"], before_id=before_id))
    return [payment_view(db, row) for row in rows]


@router.get("/admin/payments")
def all_payments(filters: Annotated[PaymentFilters, Query()], _: Moderator, db: DB):
    """Filter payment history by customer, date, or status."""
    return [payment_view(db, row) for row in history(db, "payments", filters)]
