import logging
import os
import smtplib
import socket
import uuid
from email.message import EmailMessage
from email.utils import make_msgid

from celery import Celery
from sqlalchemy import and_, delete, or_, select, update

from src.config.settings import now
from src.database.models import ActivationToken, EmailOutbox, PasswordResetToken, RefreshToken
from src.database.session import initialize, session_scope

logger = logging.getLogger(__name__)

celery = Celery("cinema", broker=os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0"))
celery.conf.beat_schedule = {
    "purge-expired-tokens": {"task": "cinema.purge_tokens", "schedule": 3600},
    "deliver-email": {"task": "cinema.deliver_email", "schedule": 10},
    "purge-sent-email": {"task": "cinema.purge_sent_email", "schedule": 86400},
}
celery.conf.broker_connection_retry_on_startup = True
celery.conf.task_ignore_result = True

BATCH_SIZE = 50
MAX_ATTEMPTS = 5
LOCK_TIMEOUT = 300  # A claim older than this belongs to a worker that crashed.
SENT_RETENTION = 30 * 86400


def retry_delay(attempts: int) -> int:
    """Exponential backoff: 1, 2, 4, 8 ... minutes, capped at one hour."""
    return min(60 * 2 ** (attempts - 1), 3600)


@celery.task(name="cinema.purge_tokens")
def purge_tokens() -> int:
    initialize()
    removed = 0
    with session_scope(write=True) as db:
        for model in (ActivationToken, PasswordResetToken, RefreshToken):
            removed += db.execute(delete(model).where(model.expires_at <= now())).rowcount  # type: ignore[attr-defined]
    return removed


@celery.task(name="cinema.purge_sent_email")
def purge_sent_email() -> int:
    initialize()
    with session_scope(write=True) as db:
        result = db.execute(delete(EmailOutbox).where(EmailOutbox.status == "sent",
                                                      EmailOutbox.sent_at <= now() - SENT_RETENTION))
        return result.rowcount  # type: ignore[attr-defined]


def claim_batch(worker: str, limit: int = BATCH_SIZE) -> list[EmailOutbox]:
    """Atomically mark due emails as 'sending' for one worker.

    SQLite write sessions start with BEGIN IMMEDIATE, so only one worker can claim at a time.
    On PostgreSQL, FOR UPDATE SKIP LOCKED gives the same guarantee without blocking.
    """
    moment = now()
    due = or_(
        and_(EmailOutbox.status == "pending", EmailOutbox.next_attempt_at <= moment),
        and_(EmailOutbox.status == "sending", EmailOutbox.locked_at <= moment - LOCK_TIMEOUT),
    )
    with session_scope(write=True) as db:
        rows = list(db.scalars(select(EmailOutbox).where(due).order_by(EmailOutbox.id).limit(limit)
                               .with_for_update(skip_locked=True)))
        for row in rows:
            row.status, row.locked_by, row.locked_at = "sending", worker, moment
            row.attempts += 1
    return rows


def mark_sent(email_id: int, worker: str) -> None:
    with session_scope(write=True) as db:
        db.execute(update(EmailOutbox)
                   .where(EmailOutbox.id == email_id, EmailOutbox.locked_by == worker)
                   .values(status="sent", sent_at=now(), locked_by=None, locked_at=None, last_error=None))


def mark_failed(email: EmailOutbox, worker: str, error: Exception) -> None:
    final = email.attempts >= MAX_ATTEMPTS
    values = {"status": "failed" if final else "pending", "locked_by": None, "locked_at": None,
              "last_error": f"{type(error).__name__}: {error}"[:1000],
              "next_attempt_at": now() + retry_delay(email.attempts)}
    with session_scope(write=True) as db:
        db.execute(update(EmailOutbox)
                   .where(EmailOutbox.id == email.id, EmailOutbox.locked_by == worker).values(**values))
    log = logger.error if final else logger.warning
    log("Email %s failed (attempt %s/%s): %s", email.id, email.attempts, MAX_ATTEMPTS, error)


def build_message(email: EmailOutbox) -> EmailMessage:
    message = EmailMessage()
    message["From"] = os.getenv("SMTP_FROM", "cinema@example.com")
    message["To"] = email.recipient
    message["Subject"] = email.subject
    # A stable Message-ID lets mail servers drop a duplicate if a crash causes a resend.
    message["Message-ID"] = make_msgid(idstring=f"outbox-{email.id}", domain="online-cinema")
    message.set_content(email.body)
    return message


def open_smtp() -> smtplib.SMTP:
    smtp = smtplib.SMTP(os.getenv("SMTP_HOST", "localhost"), int(os.getenv("SMTP_PORT", "1025")), timeout=10)
    if os.getenv("SMTP_STARTTLS") == "true":
        smtp.starttls()
    username = os.getenv("SMTP_USER")
    if username:
        smtp.login(username, os.environ["SMTP_PASSWORD"])
    return smtp


@celery.task(name="cinema.deliver_email")
def deliver_email() -> int:
    """Send due emails. Delivery is at-least-once: rows are kept with their status, never deleted on send."""
    initialize()
    worker = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    emails = claim_batch(worker)
    if not emails:
        return 0
    try:
        smtp = open_smtp()
    except (OSError, smtplib.SMTPException) as error:
        for email in emails:
            mark_failed(email, worker, error)
        return 0
    sent = 0
    with smtp:
        for email in emails:
            try:
                smtp.send_message(build_message(email))
            except (OSError, smtplib.SMTPException) as error:
                mark_failed(email, worker, error)
                continue
            mark_sent(email.id, worker)
            sent += 1
    return sent
