import smtplib

import pytest
from sqlalchemy import select, update

from src.database.models import EmailOutbox
from src.database.session import session_scope
from src.notifications import tasks
from src.notifications.emails import enqueue_email


class FakeSMTP:
    sent: list = []
    failures: set[str] = set()
    down = False

    def __init__(self, *args, **kwargs):
        if FakeSMTP.down:
            raise ConnectionRefusedError("SMTP is down")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send_message(self, message):
        if message["To"] in FakeSMTP.failures:
            raise smtplib.SMTPRecipientsRefused({message["To"]: (550, b"no")})
        FakeSMTP.sent.append(message)


@pytest.fixture
def smtp(client, monkeypatch):
    FakeSMTP.sent, FakeSMTP.failures, FakeSMTP.down = [], set(), False
    monkeypatch.setattr(tasks.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


def queue(*recipients):
    with session_scope(write=True) as db:
        for recipient in recipients:
            enqueue_email(db, recipient, "Hello", "Body")


def rows():
    with session_scope() as db:
        return {row.recipient: row for row in db.scalars(select(EmailOutbox))}


def make_due():
    with session_scope(write=True) as db:
        db.execute(update(EmailOutbox).where(EmailOutbox.status == "pending").values(next_attempt_at=0))


def test_sent_emails_are_kept_with_status(smtp):
    queue("a@example.com", "b@example.com")
    assert tasks.deliver_email() == 2
    assert tasks.deliver_email() == 0
    assert [m["To"] for m in smtp.sent] == ["a@example.com", "b@example.com"]
    assert len({m["Message-ID"] for m in smtp.sent}) == 2
    state = rows()
    assert all(row.status == "sent" and row.sent_at and row.locked_by is None for row in state.values())


def test_failed_email_is_retried_then_marked_failed(smtp):
    smtp.failures = {"bad@example.com"}
    queue("bad@example.com", "good@example.com")
    assert tasks.deliver_email() == 1
    bad = rows()["bad@example.com"]
    assert bad.status == "pending" and bad.attempts == 1 and "SMTPRecipientsRefused" in bad.last_error
    assert bad.next_attempt_at > tasks.now()
    # Not due yet: nothing happens.
    assert tasks.deliver_email() == 0 and rows()["bad@example.com"].attempts == 1

    for _ in range(tasks.MAX_ATTEMPTS - 1):
        make_due()
        tasks.deliver_email()
    bad = rows()["bad@example.com"]
    assert bad.status == "failed" and bad.attempts == tasks.MAX_ATTEMPTS
    assert [m["To"] for m in smtp.sent] == ["good@example.com"]


def test_smtp_outage_keeps_emails_for_retry(smtp):
    smtp.down = True
    queue("a@example.com")
    assert tasks.deliver_email() == 0
    row = rows()["a@example.com"]
    assert row.status == "pending" and row.attempts == 1
    smtp.down = False
    make_due()
    assert tasks.deliver_email() == 1


def test_claimed_emails_are_not_claimed_twice(smtp):
    queue("a@example.com", "b@example.com")
    first = tasks.claim_batch("worker-1")
    assert tasks.claim_batch("worker-2") == []
    assert {row.recipient for row in first} == {"a@example.com", "b@example.com"}
    # Another worker cannot finish an email it does not own.
    tasks.mark_sent(first[0].id, "worker-2")
    assert rows()[first[0].recipient].status == "sending"


def test_stale_claim_from_crashed_worker_is_recovered(smtp):
    queue("a@example.com")
    tasks.claim_batch("crashed-worker")
    with session_scope(write=True) as db:
        db.execute(update(EmailOutbox).values(locked_at=tasks.now() - tasks.LOCK_TIMEOUT - 1))
    assert tasks.deliver_email() == 1
    row = rows()["a@example.com"]
    assert row.status == "sent" and row.attempts == 2


def test_unexpected_error_affects_only_its_own_email(smtp, monkeypatch):
    queue("a@example.com", "broken@example.com", "c@example.com")
    original = tasks.build_message

    def build(email):
        if email.recipient == "broken@example.com":
            raise ValueError("malformed header")
        return original(email)

    monkeypatch.setattr(tasks, "build_message", build)
    assert tasks.deliver_email() == 2
    state = rows()
    assert state["a@example.com"].status == state["c@example.com"].status == "sent"
    broken = state["broken@example.com"]
    assert broken.status == "pending" and broken.locked_by is None
    assert broken.last_error.startswith("ValueError")
