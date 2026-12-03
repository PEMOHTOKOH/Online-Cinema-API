import secrets
import sqlite3
from typing import Literal

import jwt
from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from ..config.http import fail
from ..config.settings import base_url, now
from ..database.session_sqlite import DB, connect, found
from ..notifications.emails import outbox
from ..schemas.accounts import Change, Email, Login, Register, Reset, Token, UserUpdate
from ..security.passwords import hasher
from ..security.token_manager import Admin, User, digest, encode, key, load_session

router = APIRouter(tags=["Accounts"])


def issue_email(db: sqlite3.Connection, user: sqlite3.Row, purpose: Literal["activation", "password_reset"]) -> None:
    token = secrets.token_urlsafe(32)
    ttl = 86400 if purpose == "activation" else 3600
    db.execute(
        f"""INSERT INTO {purpose}_tokens(user_id,token,expires_at) VALUES (?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET token=excluded.token,expires_at=excluded.expires_at""",
        (user["id"], digest(token), now() + ttl),
    )
    path = "activate" if purpose == "activation" else "reset-password"
    outbox(db, user["email"], "Online Cinema | " + purpose.replace("_", " "),
           f"{base_url()}/account/{path}?token={token}")


@router.post("/account/register", status_code=201)
def register(body: Register):
    """Create an inactive user and queue a 24-hour activation email."""
    hashed = hasher.hash(body.password)
    with connect(write=True) as db:
        if db.execute("SELECT 1 FROM users WHERE email=?", (body.email.lower(),)).fetchone():
            raise fail(409, "Email already registered")
        user = db.execute("INSERT INTO users(email,hashed_password) VALUES (?,?) RETURNING id,email",
                          (body.email.lower(), hashed)).fetchone()
        db.execute("INSERT INTO carts(user_id) VALUES (?)", (user["id"],))
        issue_email(db, user, "activation")
    return {"message": "Check your email for the activation link"}


@router.post("/account/resend-activation", status_code=202)
def resend_activation(body: Email):
    """Queue another link for inactive accounts with an expired or missing token."""
    with connect(write=True) as db:
        user = db.execute(
            """SELECT u.id,u.email FROM users u LEFT JOIN activation_tokens a ON a.user_id=u.id
               WHERE u.email=? AND u.is_active=0 AND (a.expires_at IS NULL OR a.expires_at<=?)""",
            (body.email.lower(), now()),
        ).fetchone()
        if user:
            issue_email(db, user, "activation")
    return {"message": "An activation link will be emailed if eligible"}


@router.post("/account/activate")
def activate(body: Token):
    """Consume a valid activation token."""
    with connect(write=True) as db:
        row = found(db.execute("SELECT user_id FROM activation_tokens WHERE token=? AND expires_at>?",
                               (digest(body.token), now())).fetchone(), "Invalid or expired activation link")
        db.execute("UPDATE users SET is_active=1,updated_at=CURRENT_TIMESTAMP WHERE id=?", (row["user_id"],))
        db.execute("DELETE FROM activation_tokens WHERE user_id=?", (row["user_id"],))
    return {"message": "Account activated"}


@router.post("/account/forgot-password", status_code=202)
def forgot_password(body: Email):
    """Queue a one-hour reset link for an active account."""
    with connect(write=True) as db:
        user = db.execute("SELECT id,email FROM users WHERE email=? AND is_active=1",
                          (body.email.lower(),)).fetchone()
        if user:
            issue_email(db, user, "password_reset")
    return {"message": "A reset link will be emailed if eligible"}


def update_password(db: sqlite3.Connection, user_id: int, password: str) -> None:
    db.execute("UPDATE users SET hashed_password=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
               (hasher.hash(password), user_id))
    db.execute("DELETE FROM password_reset_tokens WHERE user_id=?", (user_id,))
    db.execute("DELETE FROM refresh_tokens WHERE user_id=?", (user_id,))


@router.post("/account/reset-password")
def reset_password(body: Reset):
    """Reset a password, consume its token and revoke existing sessions."""
    with connect(write=True) as db:
        row = found(db.execute(
            """SELECT t.user_id FROM password_reset_tokens t JOIN users u ON u.id=t.user_id
               WHERE t.token=? AND t.expires_at>? AND u.is_active=1""",
            (digest(body.token), now()),
        ).fetchone(), "Invalid or expired reset link")
        update_password(db, row["user_id"], body.password)
    return {"message": "Password reset"}


@router.post("/account/change-password")
def change_password(body: Change, user: User):
    """Change the signed-in user's password and revoke existing sessions."""
    with connect(write=True) as db:
        row = db.execute("SELECT hashed_password FROM users WHERE id=?", (user["id"],)).fetchone()
        if not hasher.verify(body.old_password, row["hashed_password"]):
            raise fail(400, "Incorrect current password")
        update_password(db, user["id"], body.password)
    return {"message": "Password updated"}


def login_pair(body: Login) -> dict[str, str]:
    with connect(write=True) as db:
        user = db.execute("SELECT * FROM users WHERE email=? AND is_active=1",
                          (body.email.lower(),)).fetchone()
        if user is None:
            hasher.hash(body.password)
            raise fail(401, "Invalid credentials or inactive account")
        if not hasher.verify(body.password, user["hashed_password"]):
            raise fail(401, "Invalid credentials or inactive account")
        session = secrets.token_urlsafe(32)
        expiration = now() + 7 * 86400
        tokens = {"access_token": encode(user["id"], session, "access", now() + 900),
                  "refresh_token": encode(user["id"], session, "refresh", expiration),
                  "token_type": "bearer"}
        db.execute("INSERT INTO refresh_tokens(user_id,token,expires_at) VALUES (?,?,?)",
                   (user["id"], digest(session), expiration))
        return tokens


@router.post("/account/login")
def login(body: Login) -> dict[str, str]:
    """Issue a 15-minute access JWT and a seven-day refresh JWT."""
    return login_pair(body)


@router.post("/account/refresh")
def refresh(body: Token, db: DB) -> dict[str, str]:
    """Exchange a valid refresh JWT for another access JWT."""
    user = load_session(db, body.token, "refresh")
    claims = jwt.decode(body.token, key(), algorithms=["HS256"])
    return {"access_token": encode(user["id"], claims["sid"], "access", now() + 900),
            "token_type": "bearer"}


@router.post("/account/logout")
def logout(body: Token):
    """Revoke a session and invalidate both JWT types."""
    with connect(write=True) as db:
        user = load_session(db, body.token, "refresh")
        db.execute("DELETE FROM refresh_tokens WHERE token=?", (user["session"],))
    return {"message": "Signed out"}


@router.get("/admin/users")
def list_users(_: Admin, db: DB, offset: int = 0):
    """List registered accounts and role assignments."""
    return [dict(row) for row in db.execute(
        """SELECT u.id,u.email,u.is_active,u.created_at,g.name AS role FROM users u
           JOIN user_groups g ON g.id=u.group_id ORDER BY u.id LIMIT 100 OFFSET ?""", (offset,)
    )]


@router.patch("/admin/users/{user_id}")
def update_user(user_id: int, body: UserUpdate, operator: Admin):
    """Change a user's group or activation state."""
    if user_id == operator["id"]:
        raise fail(409, "Administrators cannot change their own permissions")
    with connect(write=True) as db:
        found(db.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone())
        db.execute(
            """UPDATE users SET group_id=COALESCE((SELECT id FROM user_groups WHERE name=?),group_id),
               is_active=COALESCE(?,is_active),updated_at=CURRENT_TIMESTAMP WHERE id=?""",
            (body.group, body.is_active, user_id),
        )
        if body.is_active is True:
            db.execute("DELETE FROM activation_tokens WHERE user_id=?", (user_id,))
        if body.is_active is False:
            db.execute("DELETE FROM refresh_tokens WHERE user_id=?", (user_id,))
    return {"id": user_id}


@router.get("/account/{action}", include_in_schema=False, response_class=HTMLResponse)
def email_form(action: Literal["activate", "reset-password"]):
    """Open an emailed link and require a deliberate confirmation."""
    field = '<label>New password <input id="password" type="password" required minlength="12"></label>'
    password_field = field if action == "reset-password" else ""
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Online Cinema</title>
    <main><h1>Online Cinema</h1><form>{password_field}<button>Confirm</button></form>
    <p role="status"></p><a href="/docs/login">Open API console</a></main>
    <script>
    document.querySelector('form').onsubmit = async event => {{
      event.preventDefault();
      const data = {{token: new URLSearchParams(location.search).get('token')}};
      const password = document.querySelector('#password');
      if (password) data.password = password.value;
      const response = await fetch('/account/{action}', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(data)
      }});
      const result = await response.json();
      document.querySelector('[role=status]').textContent =
        response.ok ? result.message : JSON.stringify(result.detail);
    }};
    </script></html>"""
