import os
import smtplib
from email.message import EmailMessage

from celery import Celery

from ..config.settings import now
from ..database.session_sqlite import connect, initialize

celery = Celery("cinema", broker=os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0"))
celery.conf.beat_schedule = {
    "purge-expired-tokens": {"task": "cinema.purge_tokens", "schedule": 3600},
    "deliver-email": {"task": "cinema.deliver_email", "schedule": 10},
}
celery.conf.broker_connection_retry_on_startup = True
celery.conf.task_ignore_result = True


@celery.task(name="cinema.purge_tokens")
def purge_tokens() -> int:
    initialize()
    with connect(write=True) as db:
        return sum(db.execute(f"DELETE FROM {table} WHERE expires_at<=?", (now(),)).rowcount
                   for table in ("activation_tokens", "password_reset_tokens", "refresh_tokens"))


@celery.task(name="cinema.deliver_email")
def deliver_email() -> int:
    initialize()
    with connect() as db:
        rows = list(db.execute("SELECT * FROM email_outbox ORDER BY id LIMIT 50"))
    if not rows:
        return 0

    host = os.getenv("SMTP_HOST", "localhost")
    port = int(os.getenv("SMTP_PORT", "1025"))
    with smtplib.SMTP(host, port, timeout=10) as smtp:
        if os.getenv("SMTP_STARTTLS") == "true":
            smtp.starttls()
        username = os.getenv("SMTP_USER")
        if username:
            smtp.login(username, os.environ["SMTP_PASSWORD"])
        for row in rows:
            message = EmailMessage()
            message["From"] = os.getenv("SMTP_FROM", "cinema@example.com")
            message["To"] = row["recipient"]
            message["Subject"] = row["subject"]
            message.set_content(row["body"])
            smtp.send_message(message)
            with connect(write=True) as db:
                db.execute("DELETE FROM email_outbox WHERE id=?", (row["id"],))
    return len(rows)
