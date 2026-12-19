from typing import Annotated

from fastapi import APIRouter, Header, UploadFile
from fastapi.responses import StreamingResponse

from src.database.session import DB
from src.security.token_manager import AuthUser, Moderator
from src.services import media as service
from src.storages import s3

router = APIRouter(tags=["Video"])


@router.put("/admin/movies/{movie_id}/video")
def upload_video(movie_id: int, file: UploadFile, _: Moderator):
    """Upload an MP4 video to private storage and remove the previous one."""
    service.replace_video(movie_id, file.file, file.size, s3.storage())
    return {"movie_id": movie_id, "watch_url": f"/movies/{movie_id}/video"}


@router.get("/movies/{movie_id}/video", responses={200: {"content": {"video/mp4": {}}},
                                                   206: {"content": {"video/mp4": {}}}})
def watch(movie_id: int, user: AuthUser, db: DB, range_header: Annotated[str | None, Header(alias="Range")] = None):
    """Stream a purchased movie and support seeking with a single byte range."""
    chunks, status, headers = service.open_video(db, user.id, movie_id, range_header, s3.storage())
    return StreamingResponse(chunks, status_code=status, headers=headers, media_type="video/mp4")
