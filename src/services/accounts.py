import secrets
from typing import Any, Literal

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from src.config.http import fail
from src.config.settings import base_url, now
from src.database.models import ActivationToken, Cart, PasswordResetToken, RefreshToken, User, UserGroup
from src.database.session import found, session_scope
from src.notifications.emails import enqueue_email
from src.security.passwords import hasher
from src.security.token_manager import CurrentUser, decode, digest, encode, load_session

ACCESS_TTL = 900
REFRESH_TTL = 7 * 86400
Purpose = Literal["activation", "password_reset"]
TOKEN_MODELS: dict[Purpose, type[ActivationToken] | type[PasswordResetToken]] = {
    "activation": ActivationToken, "password_reset": PasswordResetToken,
}


def _issue_email(db: Session, user: User, purpose: Purpose) -> None:
    token = secrets.token_urlsafe(32)
    ttl = 86400 if purpose == "activation" else 3600
    model = TOKEN_MODELS[purpose]
    record: Any = db.scalar(select(model).where(model.user_id == user.id))
    if record is None:
        record = model(user_id=user.id)
        db.add(record)
    record.token = digest(token)
    record.expires_at = now() + ttl
    path = "activate" if purpose == "activation" else "reset-password"
    enqueue_email(db, user.email, "Online Cinema | " + purpose.replace("_", " "),
                  f"{base_url()}/account/{path}?token={token}")


def register(email: str, password: str) -> None:
    """Create an account without revealing whether the email is already registered.

    The response is the same either way. The mailbox owner learns what happened instead:
    an inactive account gets a fresh activation link, an active one gets a sign-in notice.
    """
    hashed = hasher.hash(password)
    with session_scope(write=True) as db:
        existing = db.scalar(select(User).where(User.email == email.lower()))
        if existing is not None:
            if existing.is_active:
                enqueue_email(db, existing.email, "Online Cinema | you already have an account",
                              "Someone tried to register with this email. If it was you, sign in or reset "
                              f"your password: {base_url()}/account/forgot-password")
            else:
                _issue_email(db, existing, "activation")
            return
        user = User(email=email.lower(), hashed_password=hashed)
        db.add(user)
        db.flush()
        db.add(Cart(user_id=user.id))
        _issue_email(db, user, "activation")


def resend_activation(email: str) -> None:
    with session_scope(write=True) as db:
        user = db.scalar(
            select(User).outerjoin(ActivationToken, ActivationToken.user_id == User.id)
            .where(User.email == email.lower(), User.is_active.is_(False),
                   (ActivationToken.expires_at.is_(None)) | (ActivationToken.expires_at <= now()))
        )
        if user:
            _issue_email(db, user, "activation")


def activate(token: str) -> None:
    with session_scope(write=True) as db:
        record = found(db.scalar(select(ActivationToken).where(
            ActivationToken.token == digest(token), ActivationToken.expires_at > now())),
            "Invalid or expired activation link")
        db.execute(update(User).where(User.id == record.user_id).values(is_active=True))
        db.delete(record)


def forgot_password(email: str) -> None:
    with session_scope(write=True) as db:
        user = db.scalar(select(User).where(User.email == email.lower(), User.is_active.is_(True)))
        if user:
            _issue_email(db, user, "password_reset")


def _set_password(db: Session, user_id: int, hashed: str) -> None:
    db.execute(update(User).where(User.id == user_id).values(hashed_password=hashed))
    db.execute(delete(PasswordResetToken).where(PasswordResetToken.user_id == user_id))
    db.execute(delete(RefreshToken).where(RefreshToken.user_id == user_id))


def reset_password(token: str, password: str) -> None:
    hashed = hasher.hash(password)
    with session_scope(write=True) as db:
        record = found(db.scalar(
            select(PasswordResetToken).join(User, User.id == PasswordResetToken.user_id)
            .where(PasswordResetToken.token == digest(token), PasswordResetToken.expires_at > now(),
                   User.is_active.is_(True))
        ), "Invalid or expired reset link")
        _set_password(db, record.user_id, hashed)


def change_password(user_id: int, old_password: str, password: str) -> None:
    with session_scope() as db:
        current_hash = db.scalar(select(User.hashed_password).where(User.id == user_id))
    # Password hashing is slow, so it runs outside the write transaction.
    if current_hash is None or not hasher.verify(old_password, current_hash):
        raise fail(400, "Incorrect current password")
    hashed = hasher.hash(password)
    with session_scope(write=True) as db:
        if db.scalar(select(User.hashed_password).where(User.id == user_id)) != current_hash:
            raise fail(409, "Password was changed concurrently. Try again")
        _set_password(db, user_id, hashed)


def login(email: str, password: str) -> dict[str, str]:
    with session_scope() as db:
        user = db.scalar(select(User).where(User.email == email.lower(), User.is_active.is_(True)))
    if user is None:
        hasher.hash(password)
        raise fail(401, "Invalid credentials or inactive account")
    if not hasher.verify(password, user.hashed_password):
        raise fail(401, "Invalid credentials or inactive account")
    session = secrets.token_urlsafe(32)
    expiration = now() + REFRESH_TTL
    with session_scope(write=True) as db:
        db.add(RefreshToken(user_id=user.id, token=digest(session), expires_at=expiration))
    return {"access_token": encode(user.id, session, "access", now() + ACCESS_TTL),
            "refresh_token": encode(user.id, session, "refresh", expiration),
            "token_type": "bearer"}


def refresh(db: Session, token: str) -> dict[str, str]:
    user = load_session(db, token, "refresh")
    claims = decode(token, "refresh")
    return {"access_token": encode(user.id, claims["sid"], "access", now() + ACCESS_TTL),
            "token_type": "bearer"}


def logout(token: str) -> None:
    with session_scope(write=True) as db:
        user = load_session(db, token, "refresh")
        db.execute(delete(RefreshToken).where(RefreshToken.token == user.session))


def list_users(db: Session, offset: int) -> list[dict[str, object]]:
    rows = db.execute(
        select(User.id, User.email, User.is_active, User.created_at, UserGroup.name.label("role"))
        .join(UserGroup, UserGroup.id == User.group_id).order_by(User.id).limit(100).offset(offset)
    )
    return [dict(row._mapping) for row in rows]


def update_user(operator: CurrentUser, user_id: int, group: str | None, is_active: bool | None) -> None:
    if user_id == operator.id:
        raise fail(409, "Administrators cannot change their own permissions")
    with session_scope(write=True) as db:
        user = found(db.get(User, user_id))
        if group is not None:
            user.group_id = found(db.scalar(select(UserGroup.id).where(UserGroup.name == group)))
        if is_active is not None:
            user.is_active = is_active
        if is_active is True:
            db.execute(delete(ActivationToken).where(ActivationToken.user_id == user_id))
        if is_active is False:
            db.execute(delete(RefreshToken).where(RefreshToken.user_id == user_id))
