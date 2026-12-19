from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from minio.error import S3Error
from sqlalchemy import update

from src.database.models import User
from src.database.session import session_scope
from src.main import app
from src.storages import s3
from src.tests.helpers import login, signup


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("JWT_SECRET", "local-tests-signing-secret-only-12345")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_placeholder")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def accounts(client):
    reader, _ = login(client, signup(client, "reader@example.com"))
    staff_body = signup(client, "staff@example.com")
    with session_scope(write=True) as db:
        db.execute(update(User).where(User.email == staff_body["email"]).values(group_id=2))
    staff, _ = login(client, staff_body)
    for table, name in [("genres", "Mystery"), ("stars", "Alex Lane"), ("certifications", "PG")]:
        assert client.post(f"/admin/references/{table}", headers=staff, json={"name": name}).status_code == 201
    return reader, staff


class FakeMinio:
    """In-memory stand-in for the MinIO client."""

    def __init__(self):
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.fail = False

    def _check(self):
        if self.fail:
            raise ConnectionRefusedError("MinIO is down")

    def bucket_exists(self, bucket):
        self._check()
        return True

    def put_object(self, bucket, name, stream, size, content_type="application/octet-stream"):
        self._check()
        self.objects[(bucket, name)] = (stream.read(size), content_type)

    def _get(self, bucket, name):
        self._check()
        if (bucket, name) not in self.objects:
            raise S3Error(None, "NoSuchKey", "Object does not exist", name, "request", "host")
        return self.objects[(bucket, name)]

    def stat_object(self, bucket, name):
        data, content_type = self._get(bucket, name)
        return SimpleNamespace(size=len(data), content_type=content_type)

    def get_object(self, bucket, name, offset=0, length=0):
        data = self._get(bucket, name)[0]
        part = data[offset:offset + length] if length else data[offset:]
        return SimpleNamespace(stream=lambda _: [part], read=lambda: part,
                               close=lambda: None, release_conn=lambda: None)

    def remove_object(self, bucket, name):
        self._check()
        self.objects.pop((bucket, name), None)

    def names(self, bucket):
        return sorted(name for b, name in self.objects if b == bucket)


@pytest.fixture
def minio(monkeypatch):
    fake = FakeMinio()
    monkeypatch.setattr(s3, "minio_client", lambda: fake)
    return fake
