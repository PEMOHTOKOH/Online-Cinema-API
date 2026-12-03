import sqlite3


def outbox(db: sqlite3.Connection, email: str, subject: str, body: str) -> None:
    db.execute("INSERT INTO email_outbox(recipient,subject,body) VALUES (?,?,?)",
               (email, subject, body))
