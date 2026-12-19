from fastapi import APIRouter, Response, UploadFile

from src.database.session import DB
from src.schemas.profiles import Profile
from src.security.token_manager import AuthUser
from src.services import profiles as service
from src.storages import s3

router = APIRouter(tags=["Profiles"])


@router.get("/account/me")
def me(user: AuthUser, db: DB):
    """Return account information and optional profile."""
    return service.account_view(db, user)


@router.put("/account/profile")
def update_profile(body: Profile, user: AuthUser):
    """Replace the editable profile fields."""
    return service.update_profile(user, body)


@router.put("/account/avatar")
def upload_avatar(file: UploadFile, user: AuthUser):
    """Upload a PNG or JPEG avatar to the private MinIO bucket and remove the previous one."""
    data = file.file.read(service.AVATAR_LIMIT + 1)
    object_name = service.replace_avatar(user.id, data, s3.storage())
    return {"avatar": object_name, "avatar_url": "/account/avatar"}


@router.get("/account/avatar", response_class=Response,
            responses={200: {"content": {"image/png": {}, "image/jpeg": {}}}})
def get_avatar(user: AuthUser, db: DB):
    """Download the signed-in user's avatar."""
    data, content_type = service.read_avatar(db, user.id, s3.storage())
    return Response(data, media_type=content_type, headers={"Cache-Control": "private, max-age=300"})


@router.get("/users/{user_id}/avatar", response_class=Response,
            responses={200: {"content": {"image/png": {}, "image/jpeg": {}}}})
def get_user_avatar(user_id: int, _: AuthUser, db: DB):
    """Download another user's avatar, for example to show it next to their comments."""
    data, content_type = service.read_avatar(db, user_id, s3.storage())
    return Response(data, media_type=content_type, headers={"Cache-Control": "private, max-age=300"})
