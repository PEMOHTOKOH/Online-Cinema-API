import io
import secrets
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config.http import fail
from src.database.models import UserProfile
from src.database.session import found, session_scope
from src.schemas.profiles import Profile
from src.security.token_manager import CurrentUser
from src.storages.s3 import AVATARS, ObjectStorage, StorageObjectNotFound

AVATAR_LIMIT = 2 * 1024 * 1024
PROFILE_FIELDS = ("id", "user_id", "first_name", "last_name", "avatar", "gender", "date_of_birth", "info")


def account_view(db: Session, user: CurrentUser) -> dict[str, object]:
    profile = db.scalar(select(UserProfile).where(UserProfile.user_id == user.id))
    data: dict[str, object] | None = None
    if profile:
        data = {field: getattr(profile, field) for field in PROFILE_FIELDS}
        data["avatar_url"] = "/account/avatar" if profile.avatar else None
    return {"id": user.id, "email": user.email, "role": user.role, "profile": data}


def _profile(db: Session, user_id: int) -> UserProfile:
    profile = db.scalar(select(UserProfile).where(UserProfile.user_id == user_id))
    if profile is None:
        profile = UserProfile(user_id=user_id)
        db.add(profile)
    return profile


def update_profile(user: CurrentUser, body: Profile) -> dict[str, object]:
    if body.date_of_birth and body.date_of_birth > date.today():
        raise fail(422, "Date of birth cannot be in the future")
    with session_scope(write=True) as db:
        profile = _profile(db, user.id)
        for field in ("first_name", "last_name", "gender", "date_of_birth", "info"):
            setattr(profile, field, getattr(body, field))
        db.flush()
        return account_view(db, user)


def detect_image(data: bytes) -> str:
    if len(data) > AVATAR_LIMIT:
        raise fail(413, "Avatar exceeds 2 MiB")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise fail(422, "Upload a PNG or JPEG")


def replace_avatar(user_id: int, data: bytes, store: ObjectStorage) -> str:
    """Upload the new avatar, point the profile at it, then delete the previous object."""
    content_type = detect_image(data)
    object_name = f"{user_id}/{secrets.token_hex(16)}"
    store.upload(AVATARS, object_name, io.BytesIO(data), len(data), content_type)
    try:
        with session_scope(write=True) as db:
            profile = _profile(db, user_id)
            previous = profile.avatar
            profile.avatar = object_name
    except Exception:
        store.remove(AVATARS, object_name)
        raise
    if previous and previous != object_name:
        store.remove(AVATARS, previous)
    return object_name


def read_avatar(db: Session, user_id: int, store: ObjectStorage) -> tuple[bytes, str]:
    object_name = found(db.scalar(select(UserProfile.avatar).where(UserProfile.user_id == user_id)),
                        "No avatar has been uploaded")
    try:
        info = store.stat(AVATARS, object_name)
        return store.read(AVATARS, object_name), info.content_type
    except StorageObjectNotFound as error:
        raise fail(404, "Avatar file is missing") from error
