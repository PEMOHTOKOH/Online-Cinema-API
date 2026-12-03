import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
import stripe
from fastapi.testclient import TestClient

from src.routes import media
from src.database.session_sqlite import connect
from src.notifications.tasks import purge_tokens
from src.main import app
from src.routes.media import byte_range

PASSWORD = "StudyPassword!123"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("JWT_SECRET", "local-tests-signing-secret-only-12345")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_placeholder")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")
    with TestClient(app) as test_client:
        yield test_client


def get_token():
    with connect() as db:
        body = db.execute("SELECT body FROM email_outbox ORDER BY id DESC LIMIT 1").fetchone()[0]
    return parse_qs(urlparse(body).query)["token"][0]


def signup(client, email):
    body = {"email": email, "password": PASSWORD}
    assert client.post("/account/register", json=body).status_code == 201
    assert client.post("/account/activate", json={"token": get_token()}).status_code == 200
    return body


def login(client, body):
    response = client.post("/account/login", json=body)
    assert response.status_code == 200
    tokens = response.json()
    return {"Authorization": "Bearer " + tokens["access_token"]}, tokens


def test_activation_expiry_password_reset_and_revocation(client):
    body = {"email": "reader@example.com", "password": PASSWORD}
    assert client.post("/account/register", json={**body, "password": "weak"}).status_code == 422
    assert client.post("/account/register", json=body).status_code == 201
    assert client.post("/account/register", json={**body, "email": "Reader@example.com"}).status_code == 409
    assert client.post("/account/login", json=body).status_code == 401
    old = get_token()
    with connect(write=True) as db:
        db.execute("UPDATE activation_tokens SET expires_at=0")
    assert client.post("/account/activate", json={"token": old}).status_code == 404
    assert purge_tokens() == 1
    assert client.post("/account/resend-activation", json={"email": body["email"]}).status_code == 202
    activation = {"token": get_token()}
    assert client.post("/account/activate", json=activation).status_code == 200
    assert client.post("/account/activate", json=activation).status_code == 404
    headers, tokens = login(client, body)
    refresh = {"token": tokens["refresh_token"]}
    assert client.get("/docs").status_code == 401
    assert client.get("/openapi.json", headers=headers).json()["openapi"].startswith("3.")
    assert client.post("/account/refresh", json=refresh).status_code == 200
    assert client.post("/account/logout", json=refresh).status_code == 200
    assert client.get("/account/me", headers=headers).status_code == 401
    assert client.post("/account/refresh", json=refresh).status_code == 401
    headers, _ = login(client, body)
    assert client.post("/account/forgot-password", json={"email": body["email"]}).status_code == 202
    reset = {"token": get_token(), "password": "DifferentPass!123"}
    assert client.post("/account/reset-password", json=reset).status_code == 200
    assert client.post("/account/reset-password", json=reset).status_code == 404
    assert client.get("/account/me", headers=headers).status_code == 401
    assert client.post("/account/login", json=body).status_code == 401
    headers, _ = login(client, {**body, "password": reset["password"]})
    assert client.post("/account/change-password", headers=headers,
                       json={"old_password": reset["password"], "password": PASSWORD}).status_code == 200


def create_movie(client, headers, **changes):
    body = {"name": "Night Train", "year": 2024, "time": 93, "imdb": 8, "votes": 1000,
            "description": "A mystery aboard a train", "price": "5.25",
            "certification_id": 1, "genre_ids": [1], "star_ids": [1], **changes}
    response = client.post("/admin/movies", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def accounts(client):
    reader, _ = login(client, signup(client, "reader@example.com"))
    staff_body = signup(client, "staff@example.com")
    with connect(write=True) as db:
        db.execute("UPDATE users SET group_id=2 WHERE email=?", (staff_body["email"],))
    staff, _ = login(client, staff_body)
    for table, name in [("genres", "Mystery"), ("stars", "Alex Lane"), ("certifications", "PG")]:
        assert client.post(f"/admin/references/{table}", headers=staff, json={"name": name}).status_code == 201
    return reader, staff


def test_catalog_reactions_comments_and_permissions(client, accounts):
    reader, staff = accounts
    movie = create_movie(client, staff)
    cheaper = create_movie(client, staff, name="Day Train", year=2020, price="2.00")
    found = client.get("/movies", params={"q": "lane", "genre_id": 1, "sort": "price", "page_size": 1}).json()
    assert found["total"] == 2 and found["items"][0]["id"] == cheaper
    assert client.get("/movies", params={"year": 2024, "min_imdb": 8}).json()["total"] == 1
    assert client.get("/genres").json()[0]["movie_count"] == 2
    assert client.post("/admin/references/stars", headers=reader, json={"name": "Forbidden"}).status_code == 403
    assert client.get("/admin/users", headers=staff).status_code == 403
    assert client.put(f"/favorites/{movie}", headers=reader).status_code == 204
    assert client.get("/favorites?q=mystery", headers=reader).json()["total"] == 1
    assert client.put(f"/movies/{movie}/rating", headers=reader, json={"value": 11}).status_code == 422
    assert client.put(f"/movies/{movie}/rating", headers=reader, json={"value": 9}).status_code == 204
    assert client.put(f"/movies/{movie}/reaction", headers=reader, json={"value": -1}).status_code == 204
    detail = client.get(f"/movies/{movie}").json()
    assert detail["average_rating"] == 9 and detail["dislikes"] == 1
    comment = client.post(f"/movies/{movie}/comments", headers=reader, json={"text": "Great"}).json()
    assert client.post(f"/movies/{movie}/comments", headers=staff,
                       json={"text": "Thanks", "parent_id": comment["id"]}).status_code == 201
    for _ in range(2):
        assert client.put(f"/comments/{comment['id']}/like", headers=staff).status_code == 204
    assert [n["kind"] for n in client.get("/notifications", headers=reader).json()] == ["like", "reply"]


def webhook(client, kind, obj):
    body = json.dumps({"id": "evt_test", "object": "event", "type": kind, "data": {"object": obj}})
    timestamp = str(int(time.time()))
    signature = hmac.new(b"whsec_test", f"{timestamp}.{body}".encode(), hashlib.sha256).hexdigest()
    return client.post("/payments/stripe/webhook", content=body,
                       headers={"Stripe-Signature": f"t={timestamp},v1={signature}"})


def test_checkout_webhook_and_refund(client, accounts, monkeypatch):
    reader, staff = accounts
    movie = create_movie(client, staff)
    assert client.get(f"/movies/{movie}/video", headers=reader).status_code == 403
    for _ in range(2):
        assert client.put(f"/cart/{movie}", headers=reader).status_code == 204
    assert len(client.get("/cart", headers=reader).json()) == 1
    assert client.delete(f"/admin/movies/{movie}", headers=staff).status_code == 409
    order = client.post("/orders", headers=reader).json()["order"]
    assert order["total_amount"] == "5.25"
    assert client.post("/orders", headers=reader).status_code == 409
    checkout = f"/orders/{order['id']}/checkout"
    with connect(write=True) as db:
        db.execute("UPDATE movies SET price=600 WHERE id=?", (movie,))
    assert client.post(checkout, headers=reader, json={"total_amount": "5.25"}).status_code == 409
    monkeypatch.setattr(stripe.checkout.Session, "create",
                        lambda **kwargs: SimpleNamespace(id="cs_test", url="https://example.com/checkout"))
    response = client.post(checkout, headers=reader, json={"total_amount": "6.00"})
    assert response.status_code == 200
    assert client.post("/payments/stripe/webhook", content="{}", headers={"Stripe-Signature": "bogus"}).status_code == 400
    data = {"id": "cs_test", "object": "checkout.session", "amount_total": 600, "currency": "usd",
            "payment_status": "paid", "metadata": {"order_id": str(order["id"])}, "payment_intent": "pi_test"}
    for _ in range(2):
        assert webhook(client, "checkout.session.completed", data).status_code == 200
    assert client.get("/cart", headers=reader).json() == []
    assert client.get("/purchased", headers=reader).json()[0]["id"] == movie
    assert client.get(f"/movies/{movie}/video", headers=reader).status_code == 404
    video_url = f"/movies/{movie}/video"
    video_data = b"\x00\x00\x00\x0cftypmp42demo"
    stored = {}

    def put_object(bucket, key, stream, size, **kwargs):
        stored[key] = stream.read(size)

    def get_object(bucket, key, *, offset, length):
        return SimpleNamespace(stream=lambda _: [stored[key][offset:offset + length]],
                               close=lambda: None, release_conn=lambda: None)

    monkeypatch.setattr(media, "storage", lambda: SimpleNamespace(
        bucket_exists=lambda _: True, put_object=put_object,
        stat_object=lambda _, key: SimpleNamespace(size=len(stored[key])), get_object=get_object,
    ))
    uploaded = client.put(f"/admin/movies/{movie}/video", headers=staff,
                          files={"file": ("movie.mp4", video_data, "video/mp4")})
    assert uploaded.status_code == 200
    streamed = client.get(video_url, headers={**reader, "Range": "bytes=4-7"})
    assert streamed.status_code == 206 and streamed.content == b"ftyp"
    assert client.get(video_url, headers={**reader, "Range": "bytes=100-"}).status_code == 416
    assert client.put(f"/cart/{movie}", headers=reader).status_code == 409
    assert client.delete(f"/admin/movies/{movie}?remove_from_carts=true", headers=staff).status_code == 409
    payments = client.get("/payments", headers=reader).json()
    assert len(payments) == 1 and payments[0]["amount"] == "6.00"
    assert client.post(f"/orders/{order['id']}/refund-request", headers=reader).status_code == 202
    monkeypatch.setattr(stripe.Refund, "create", lambda **kwargs: None)
    assert client.post(f"/admin/orders/{order['id']}/refund", headers=staff).status_code == 202
    assert webhook(client, "charge.refunded", {"id": "ch_test", "object": "charge", "refunded": True,
                                              "payment_intent": "pi_test", "amount_refunded": 600}).status_code == 200
    assert client.get("/purchased", headers=reader).json() == []
    assert client.get(video_url, headers=reader).status_code == 403
    assert client.get("/payments", headers=reader).json()[0]["status"] == "refunded"


@pytest.mark.parametrize(("header", "expected"), [
    ("bytes=0-0", (0, 0)),
    ("bytes=10-", (10, 99)),
    ("bytes=-20", (80, 99)),
    ("bytes=50-200", (50, 99)),
])
def test_video_byte_range(header, expected):
    assert byte_range(header, 100) == expected
