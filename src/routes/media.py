import re
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from minio.error import S3Error

from ..config.http import fail
from ..database.session_sqlite import DB, connect, found
from ..security.token_manager import Moderator, User
from ..storages.s3 import storage
from .commerce import purchase
from .movies import find_movie

router = APIRouter(tags=["Video"])
BUCKET = "movies"


@router.put("/admin/movies/{movie_id}/video")
def upload_video(movie_id: int, file: UploadFile, _: Moderator, db: DB):
    """Upload an MP4 video to private storage."""
    find_movie(db, movie_id)
    size = file.size
    if size is None or size < 12 or size > 1024**3:
        raise fail(422, "Upload an MP4 file up to 1 GiB")
    if file.file.read(12)[4:8] != b"ftyp":
        raise fail(422, "Upload an MP4 file")
    file.file.seek(0)
    client = storage()
    if not client.bucket_exists(BUCKET):
        try:
            client.make_bucket(BUCKET)
        except S3Error as error:
            if error.code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                raise
    key = f"{movie_id}/{uuid4()}.mp4"
    client.put_object(BUCKET, key, file.file, size, content_type="video/mp4")
    with connect(write=True) as writer:
        find_movie(writer, movie_id)
        writer.execute("""INSERT INTO movie_videos(movie_id,object_name) VALUES (?,?)
                          ON CONFLICT(movie_id) DO UPDATE SET object_name=excluded.object_name""",
                       (movie_id, key))
    return {"movie_id": movie_id, "watch_url": f"/movies/{movie_id}/video"}


def byte_range(header: str, size: int) -> tuple[int, int]:
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", header)
    error = HTTPException(416, "Range not satisfiable", headers={"Content-Range": f"bytes */{size}"})
    if not match or not any(match.groups()):
        raise error
    start, end = match.groups()
    if not start:
        count = int(end)
        if count == 0:
            raise error
        return max(0, size - count), size - 1
    first = int(start)
    last = min(int(end), size - 1) if end else size - 1
    if first > last:
        raise error
    return first, last


@router.get("/movies/{movie_id}/video", responses={200: {"content": {"video/mp4": {}}},
                                                   206: {"content": {"video/mp4": {}}}})
def watch(movie_id: int, user: User, db: DB, range_header: Annotated[str | None, Header(alias="Range")] = None):
    """Stream a purchased movie and support seeking with a single byte range."""
    if not purchase(db, user["id"], movie_id, "paid"):
        raise fail(403, "Purchase this movie to watch it")
    movie = found(db.execute("SELECT object_name FROM movie_videos WHERE movie_id=?", (movie_id,)).fetchone(),
                  "No video has been uploaded")
    client = storage()
    key = movie["object_name"]
    size = client.stat_object(BUCKET, key).size
    if not size:
        raise fail(502, "Video is unavailable")
    first, last = byte_range(range_header, size) if range_header else (0, size - 1)
    length = last - first + 1
    headers = {"Accept-Ranges": "bytes", "Content-Length": str(length), "Cache-Control": "private, no-store"}
    if range_header:
        headers["Content-Range"] = f"bytes {first}-{last}/{size}"

    def chunks():
        response = client.get_object(BUCKET, key, offset=first, length=length)
        try:
            yield from response.stream(256 * 1024)
        finally:
            response.close()
            response.release_conn()

    return StreamingResponse(chunks(), status_code=206 if range_header else 200,
                             headers=headers, media_type="video/mp4")
