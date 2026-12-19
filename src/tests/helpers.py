import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs, urlparse

from sqlalchemy import select

from src.database.models import EmailOutbox
from src.database.session import session_scope

PASSWORD = "StudyPassword!123"


def get_token():
    with session_scope() as db:
        body = db.scalar(select(EmailOutbox.body).order_by(EmailOutbox.id.desc()).limit(1))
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


def create_movie(client, headers, **changes):
    body = {"name": "Night Train", "year": 2024, "time": 93, "imdb": 8, "votes": 1000,
            "description": "A mystery aboard a train", "price": "5.25",
            "certification_id": 1, "genre_ids": [1], "star_ids": [1], **changes}
    response = client.post("/admin/movies", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def webhook(client, kind, obj):
    body = json.dumps({"id": "evt_test", "object": "event", "type": kind, "data": {"object": obj}})
    timestamp = str(int(time.time()))
    signature = hmac.new(b"whsec_test", f"{timestamp}.{body}".encode(), hashlib.sha256).hexdigest()
    return client.post("/payments/stripe/webhook", content=body,
                       headers={"Stripe-Signature": f"t={timestamp},v1={signature}"})
