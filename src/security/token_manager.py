import hashlib
import os
from dataclasses import dataclass
from typing import Annotated, Any

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config.http import fail
from src.config.settings import now
from src.database.models import RefreshToken, User, UserGroup
from src.database.session import session_scope

bearer = HTTPBearer(auto_error=False)
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


@dataclass(frozen=True)
class CurrentUser:
    id: int
    email: str
    group_id: int
    role: str
    session: str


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


def decode(token: str, kind: str) -> dict[str, Any]:
    try:
        claims = jwt.decode(token, key(), algorithms=["HS256"],
                            options={"require": ["exp", "sub", "sid", "kind"]})
    except jwt.InvalidTokenError as error:
        raise fail(401, "Invalid or expired token") from error
    if claims["kind"] != kind:
        raise fail(401, "Invalid token type")
    return claims


def load_session(db: Session, token: str, kind: str) -> CurrentUser:
    claims = decode(token, kind)
    row = db.execute(
        select(User.id, User.email, User.group_id, UserGroup.name, RefreshToken.token)
        .join(UserGroup, UserGroup.id == User.group_id)
        .join(RefreshToken, RefreshToken.user_id == User.id)
        .where(User.id == int(claims["sub"]), RefreshToken.token == digest(claims["sid"]),
               RefreshToken.expires_at > now(), User.is_active.is_(True))
    ).first()
    if row is None:
        raise fail(401, "Session revoked")
    return CurrentUser(id=row[0], email=row[1], group_id=row[2], role=row[3], session=row[4])


def current_user(request: Request, credentials: Bearer) -> CurrentUser:
    token = credentials.credentials if credentials else request.cookies.get("cinema_docs")
    if not token:
        raise fail(401, "Sign in to continue")
    # A short session of its own: authentication must not keep a transaction open for the whole request.
    with session_scope() as db:
        return load_session(db, token, "access")


AuthUser = Annotated[CurrentUser, Depends(current_user)]


def moderator(user: AuthUser) -> CurrentUser:
    if user.group_id < 2:
        raise fail(403, "Moderator access required")
    return user


def admin(user: AuthUser) -> CurrentUser:
    if user.group_id != 3:
        raise fail(403, "Administrator access required")
    return user


Moderator = Annotated[CurrentUser, Depends(moderator)]
Admin = Annotated[CurrentUser, Depends(admin)]
