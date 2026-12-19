import re
from collections.abc import Iterator
from typing import BinaryIO
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.config.http import fail
from src.database.models import MovieVideo
from src.database.session import found, session_scope
from src.services.commerce import is_purchased
from src.services.movies import get_movie
from src.storages.s3 import MOVIES, ObjectStorage, StorageObjectNotFound

MAX_VIDEO_SIZE = 1024**3
CHUNK_SIZE = 256 * 1024


def check_mp4(stream: BinaryIO, size: int | None) -> int:
    if size is None or size < 12 or size > MAX_VIDEO_SIZE:
        raise fail(422, "Upload an MP4 file up to 1 GiB")
    header = stream.read(12)
    stream.seek(0)
    if header[4:8] != b"ftyp":
        raise fail(422, "Upload an MP4 file")
    return size


def replace_video(movie_id: int, stream: BinaryIO, size: int | None, store: ObjectStorage) -> str:
    """Upload a new video, point the movie at it, then delete the previous object."""
    with session_scope() as db:
        get_movie(db, movie_id)
    size = check_mp4(stream, size)
    # The upload can take minutes, so no transaction is open while it runs.
    object_name = f"{movie_id}/{uuid4()}.mp4"
    store.upload(MOVIES, object_name, stream, size, "video/mp4")
    try:
        with session_scope(write=True) as db:
            get_movie(db, movie_id)
            video = db.get(MovieVideo, movie_id)
            previous = video.object_name if video else None
            if video is None:
                db.add(MovieVideo(movie_id=movie_id, object_name=object_name))
            else:
                video.object_name = object_name
    except Exception:
        store.remove(MOVIES, object_name)
        raise
    if previous and previous != object_name:
        store.remove(MOVIES, previous)
    return object_name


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


def open_video(db: Session, user_id: int, movie_id: int, range_header: str | None,
               store: ObjectStorage) -> tuple[Iterator[bytes], int, dict[str, str]]:
    if not is_purchased(db, user_id, movie_id, "paid"):
        raise fail(403, "Purchase this movie to watch it")
    object_name = found(db.scalar(select(MovieVideo.object_name).where(MovieVideo.movie_id == movie_id)),
                        "No video has been uploaded")
    try:
        size = store.stat(MOVIES, object_name).size
    except StorageObjectNotFound as error:
        raise fail(404, "Video file is missing") from error
    if not size:
        raise fail(502, "Video is unavailable")
    first, last = byte_range(range_header, size) if range_header else (0, size - 1)
    length = last - first + 1
    headers = {"Accept-Ranges": "bytes", "Content-Length": str(length), "Cache-Control": "private, no-store"}
    if range_header:
        headers["Content-Range"] = f"bytes {first}-{last}/{size}"
    # Open the object before the response starts so storage errors still produce a proper status code.
    response = store.open(MOVIES, object_name, offset=first, length=length)

    def chunks() -> Iterator[bytes]:
        try:
            yield from response.stream(CHUNK_SIZE)
        finally:
            response.close()
            response.release_conn()

    return chunks(), 206 if range_header else 200, headers
