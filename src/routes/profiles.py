import io
import secrets
from datetime import date

from fastapi import APIRouter, UploadFile

from ..config.http import fail
from ..database.session_sqlite import DB, connect
from ..schemas.profiles import Profile
from ..security.token_manager import User
from ..storages.s3 import storage

router = APIRouter(tags=["Profiles"])


@router.get("/account/me")
def me(user: User, db: DB):
    """Return account information and optional profile."""
    profile = db.execute("SELECT * FROM user_profiles WHERE user_id=?", (user["id"],)).fetchone()
    return {"id": user["id"], "email": user["email"], "role": user["role"],
            "profile": dict(profile) if profile else None}


@router.put("/account/profile")
def update_profile(body: Profile, user: User):
    """Replace the editable profile fields."""
    if body.date_of_birth and body.date_of_birth > date.today():
        raise fail(422, "Date of birth cannot be in the future")
    with connect(write=True) as db:
        db.execute(
            """INSERT INTO user_profiles(user_id,first_name,last_name,gender,date_of_birth,info)
               VALUES (?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET
               first_name=excluded.first_name,last_name=excluded.last_name,gender=excluded.gender,
               date_of_birth=excluded.date_of_birth,info=excluded.info""",
            (user["id"], body.first_name, body.last_name, body.gender,
             body.date_of_birth.isoformat() if body.date_of_birth else None, body.info),
        )
        return me(user, db)


@router.put("/account/avatar")
def upload_avatar(file: UploadFile, user: User):
    """Upload a PNG or JPEG avatar to the private MinIO bucket."""
    data = file.file.read(2 * 1024 * 1024 + 1)
    if len(data) > 2 * 1024 * 1024:
        raise fail(413, "Avatar exceeds 2 MiB")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        kind = "jpeg"
    else:
        raise fail(422, "Upload a PNG or JPEG")
    client = storage()
    if not client.bucket_exists("avatars"):
        from minio.error import S3Error

        try:
            client.make_bucket("avatars")
        except S3Error as error:
            if error.code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                raise
    object_name = f"{user['id']}/{secrets.token_hex(16)}"
    client.put_object("avatars", object_name, io.BytesIO(data), len(data), content_type=f"image/{kind}")
    with connect(write=True) as db:
        db.execute("""INSERT INTO user_profiles(user_id,avatar) VALUES (?,?)
                      ON CONFLICT(user_id) DO UPDATE SET avatar=excluded.avatar""", (user["id"], object_name))
    return {"avatar": object_name}
