from types import SimpleNamespace

import pytest
import stripe
from sqlalchemy import event, update
from sqlalchemy.exc import OperationalError

from src.database.models import Movie
from src.database.session import engines, session_scope
from src.tests.helpers import create_movie


def place_order(client, reader, staff, **movie):
    movie_id = create_movie(client, staff, **movie)
    assert client.put(f"/cart/{movie_id}", headers=reader).status_code == 204
    return movie_id, client.post("/orders", headers=reader).json()["order"]


def open_transactions():
    """Track database transactions that are open right now."""
    engine, _ = engines()
    state = {"open": 0}
    event.listen(engine, "begin", lambda conn: state.__setitem__("open", state["open"] + 1))
    event.listen(engine, "commit", lambda conn: state.__setitem__("open", state["open"] - 1))
    event.listen(engine, "rollback", lambda conn: state.__setitem__("open", state["open"] - 1))
    return state


def test_date_range_validation(client, accounts):
    _, staff = accounts
    for path in ("/admin/orders", "/admin/payments"):
        bad = client.get(path, headers=staff, params={"from_date": "2026-05-02", "to_date": "2026-05-01"})
        assert bad.status_code == 422
        assert "from_date" in str(bad.json()["detail"])
        same_day = client.get(path, headers=staff, params={"from_date": "2026-05-01", "to_date": "2026-05-01"})
        assert same_day.status_code == 200


def test_date_filters_include_whole_days(client, accounts):
    reader, staff = accounts
    _, order = place_order(client, reader, staff)
    day = order["created_at"][:10]
    found = client.get("/admin/orders", headers=staff, params={"from_date": day, "to_date": day}).json()
    assert [row["id"] for row in found] == [order["id"]]
    assert client.get("/admin/orders", headers=staff, params={"to_date": "2000-01-01"}).json() == []


def test_stripe_calls_run_outside_transactions(client, accounts, monkeypatch):
    reader, staff = accounts
    _, order = place_order(client, reader, staff)
    state = open_transactions()
    seen = []

    def create(**kwargs):
        seen.append(state["open"])
        return SimpleNamespace(id="cs_first", url="https://example.com/first")

    def retrieve(checkout_id, **kwargs):
        seen.append(state["open"])
        return SimpleNamespace(status="open", url="https://example.com/first")

    def expire(checkout_id, **kwargs):
        seen.append(state["open"])

    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    monkeypatch.setattr(stripe.checkout.Session, "retrieve", retrieve)
    monkeypatch.setattr(stripe.checkout.Session, "expire", expire)
    checkout = f"/orders/{order['id']}/checkout"
    assert client.post(checkout, headers=reader, json={"total_amount": "5.25"}).json()["checkout_url"].endswith("first")
    # Same prices: the open session is reused.
    assert client.post(checkout, headers=reader, json={"total_amount": "5.25"}).status_code == 200
    assert client.post(f"/orders/{order['id']}/cancel", headers=reader).status_code == 200
    assert seen and all(count == 0 for count in seen)
    payments = client.get("/payments", headers=reader).json()
    assert payments[0]["status"] == "canceled"


def test_checkout_conflict_expires_new_session(client, accounts, monkeypatch):
    reader, staff = accounts
    movie, order = place_order(client, reader, staff)
    expired = []

    def create(**kwargs):
        # A moderator changes the price while the Stripe request is in flight.
        with session_scope(write=True) as db:
            db.execute(update(Movie).where(Movie.id == movie).values(price=900))
        return SimpleNamespace(id="cs_race", url="https://example.com/race")

    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    monkeypatch.setattr(stripe.checkout.Session, "retrieve",
                        lambda checkout_id, **kwargs: SimpleNamespace(status="open"))
    monkeypatch.setattr(stripe.checkout.Session, "expire", lambda checkout_id, **kwargs: expired.append(checkout_id))
    response = client.post(f"/orders/{order['id']}/checkout", headers=reader, json={"total_amount": "5.25"})
    assert response.status_code == 409
    assert expired == ["cs_race"]
    assert client.get(f"/orders/{order['id']}", headers=reader).json()["status"] == "pending"


def test_completed_checkout_cannot_be_canceled(client, accounts, monkeypatch):
    reader, staff = accounts
    _, order = place_order(client, reader, staff)
    monkeypatch.setattr(stripe.checkout.Session, "create",
                        lambda **kwargs: SimpleNamespace(id="cs_done", url="https://example.com/done"))
    assert client.post(f"/orders/{order['id']}/checkout", headers=reader,
                       json={"total_amount": "5.25"}).status_code == 200
    monkeypatch.setattr(stripe.checkout.Session, "retrieve",
                        lambda checkout_id, **kwargs: SimpleNamespace(status="complete"))
    assert client.post(f"/orders/{order['id']}/cancel", headers=reader).status_code == 409
    assert client.get(f"/orders/{order['id']}", headers=reader).json()["status"] == "pending"


def test_database_error_after_stripe_call_expires_the_new_session(client, accounts, monkeypatch):
    from src.services import commerce

    reader, staff = accounts
    _, order = place_order(client, reader, staff)
    expired = []
    calls = {"count": 0}
    load_order = commerce._load_order

    def flaky_load_order(*args):
        calls["count"] += 1
        if calls["count"] == 2:  # the write transaction after the Stripe call
            raise OperationalError("UPDATE orders", {}, Exception("database is locked"))
        return load_order(*args)

    monkeypatch.setattr(commerce, "_load_order", flaky_load_order)
    monkeypatch.setattr(stripe.checkout.Session, "create",
                        lambda **kwargs: SimpleNamespace(id="cs_orphan", url="https://example.com/orphan"))
    monkeypatch.setattr(stripe.checkout.Session, "retrieve",
                        lambda checkout_id, **kwargs: SimpleNamespace(status="open"))
    monkeypatch.setattr(stripe.checkout.Session, "expire", lambda checkout_id, **kwargs: expired.append(checkout_id))
    with pytest.raises(OperationalError):
        client.post(f"/orders/{order['id']}/checkout", headers=reader, json={"total_amount": "5.25"})
    assert expired == ["cs_orphan"]
