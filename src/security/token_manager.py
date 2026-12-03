import hashlib
import os
import sqlite3
from typing import Annotated

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..config.http import fail
from ..config.settings import now
from ..database.session_sqlite import DB

bearer = HTTPBearer(auto_error=False)
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def key() -> str:
    secret = os.getenv("JWT_SECRET", "")
    if len(secret) < 32:
        raise fail(503, "JWT_SECRET must contain at least 32 characters")
    return secret


def encode(user_id: int, session: str, kind: str, expiration: int) -> str:
    return jwt.encode({"sub": str(user_id), "sid": session, "kind": kind,
                       "exp": expiration, "iat": now()}, key(), algorithm="HS256")


def load_session(db: sqlite3.Connection, token: str, kind: str) -> sqlite3.Row:
    try:
        claims = jwt.decode(token, key(), algorithms=["HS256"],
                            options={"require": ["exp", "sub", "sid", "kind"]})
    except jwt.InvalidTokenError as error:
        raise fail(401, "Invalid or expired token") from error
    if claims["kind"] != kind:
        raise fail(401, "Invalid token type")
    row = db.execute(
        """SELECT u.id,u.email,u.group_id,g.name AS role,r.token AS session
           FROM users u JOIN refresh_tokens r ON r.user_id=u.id
           JOIN user_groups g ON g.id=u.group_id
           WHERE u.id=? AND r.token=? AND r.expires_at>? AND u.is_active=1""",
        (claims["sub"], digest(claims["sid"]), now()),
    ).fetchone()
    if row is None:
        raise fail(401, "Session revoked")
    return row


def current_user(request: Request, db: DB, credentials: Bearer) -> sqlite3.Row:
    token = credentials.credentials if credentials else request.cookies.get("cinema_docs")
    if not token:
        raise fail(401, "Sign in to continue")
    return load_session(db, token, "access")


User = Annotated[sqlite3.Row, Depends(current_user)]


def moderator(user: User) -> sqlite3.Row:
    if user["group_id"] < 2:
        raise fail(403, "Moderator access required")
    return user


def admin(user: User) -> sqlite3.Row:
    if user["group_id"] != 3:
        raise fail(403, "Administrator access required")
    return user


Moderator = Annotated[sqlite3.Row, Depends(moderator)]
Admin = Annotated[sqlite3.Row, Depends(admin)]
