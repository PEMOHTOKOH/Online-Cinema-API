from sqlalchemy.orm import Session

from src.database.models import EmailOutbox


def enqueue_email(db: Session, recipient: str, subject: str, body: str) -> None:
    """Queue an email in the same transaction as the change that triggers it."""
    db.add(EmailOutbox(recipient=recipient, subject=subject, body=body))
