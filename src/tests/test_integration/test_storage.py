from sqlalchemy import update

from src.database.models import Order
from src.database.session import session_scope
from src.tests.helpers import create_movie

PNG = b"\x89PNG\r\n\x1a\n" + b"first"
JPEG = b"\xff\xd8\xff" + b"second"
MP4 = b"\x00\x00\x00\x0cftypmp42demo"


def upload_avatar(client, headers, data, name="avatar.png"):
    return client.put("/account/avatar", headers=headers, files={"file": (name, data, "image/png")})


def test_avatar_upload_retrieve_and_replace(client, accounts, minio):
    reader, staff = accounts
    assert client.get("/account/avatar", headers=reader).status_code == 404

    first = upload_avatar(client, reader, PNG)
    assert first.status_code == 200
    assert client.get("/account/me", headers=reader).json()["profile"]["avatar_url"] == "/account/avatar"
    avatar = client.get("/account/avatar", headers=reader)
    assert avatar.status_code == 200
    assert avatar.content == PNG and avatar.headers["content-type"] == "image/png"

    second = upload_avatar(client, reader, JPEG, "avatar.jpg")
    assert second.status_code == 200
    # The replaced object is removed from storage, only the current one remains.
    assert minio.names("avatars") == [second.json()["avatar"]]
    assert client.get("/account/avatar", headers=reader).content == JPEG

    reader_id = client.get("/account/me", headers=reader).json()["id"]
    assert client.get(f"/users/{reader_id}/avatar", headers=staff).content == JPEG
    assert client.get(f"/users/{reader_id}/avatar").status_code == 401


def test_avatar_validation(client, accounts, minio):
    reader, _ = accounts
    assert upload_avatar(client, reader, b"GIF89a").status_code == 422
    assert upload_avatar(client, reader, PNG + b"0" * (2 * 1024 * 1024)).status_code == 413
    assert minio.names("avatars") == []


def test_storage_outage_returns_503(client, accounts, minio):
    reader, staff = accounts
    minio.fail = True
    response = upload_avatar(client, reader, PNG)
    assert response.status_code == 503
    assert "storage" in response.json()["detail"].lower()

    movie = create_movie(client, staff)
    response = client.put(f"/admin/movies/{movie}/video", headers=staff,
                          files={"file": ("movie.mp4", MP4, "video/mp4")})
    assert response.status_code == 503

    minio.fail = False
    assert upload_avatar(client, reader, PNG).status_code == 200
    minio.fail = True
    assert client.get("/account/avatar", headers=reader).status_code == 503


def test_video_replace_removes_old_object_and_stream_errors(client, accounts, minio):
    reader, staff = accounts
    movie = create_movie(client, staff)
    upload = {"file": ("movie.mp4", MP4, "video/mp4")}
    assert client.put(f"/admin/movies/{movie}/video", headers=staff, files=upload).status_code == 200
    first = minio.names("movies")
    assert client.put(f"/admin/movies/{movie}/video", headers=staff, files=upload).status_code == 200
    second = minio.names("movies")
    assert len(first) == len(second) == 1 and first != second

    # Give the reader a paid order so the stream endpoint reaches storage.
    assert client.put(f"/cart/{movie}", headers=reader).status_code == 204
    order = client.post("/orders", headers=reader).json()["order"]
    with session_scope(write=True) as db:
        db.execute(update(Order).where(Order.id == order["id"]).values(status="paid"))
    assert client.get(f"/movies/{movie}/video", headers=reader).content == MP4
    minio.fail = True
    assert client.get(f"/movies/{movie}/video", headers=reader).status_code == 503
    minio.fail = False
    minio.objects.clear()
    assert client.get(f"/movies/{movie}/video", headers=reader).status_code == 404


def test_video_upload_to_missing_movie_does_not_touch_storage(client, accounts, minio):
    _, staff = accounts
    response = client.put("/admin/movies/999/video", headers=staff,
                          files={"file": ("movie.mp4", MP4, "video/mp4")})
    assert response.status_code == 404
    assert minio.names("movies") == []
