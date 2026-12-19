import logging
import os
from dataclasses import dataclass
from typing import Any, BinaryIO

from minio import Minio
from minio.error import InvalidResponseError, S3Error, ServerError
from urllib3.exceptions import HTTPError

logger = logging.getLogger(__name__)

AVATARS = "avatars"
MOVIES = "movies"

_NOT_FOUND = {"NoSuchKey", "NoSuchObject", "NoSuchBucket"}
_BUCKET_EXISTS = {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}
_FAILURES = (S3Error, ServerError, InvalidResponseError, HTTPError, OSError, ValueError)


class StorageError(Exception):
    """Object storage is unreachable or rejected the request."""


class StorageObjectNotFound(StorageError):
    """The requested object does not exist."""


@dataclass(frozen=True)
class ObjectInfo:
    size: int
    content_type: str


def minio_client() -> Minio:
    return Minio(os.getenv("MINIO_ENDPOINT", "localhost:9000"),
                 access_key=os.getenv("MINIO_ROOT_USER"), secret_key=os.getenv("MINIO_ROOT_PASSWORD"),
                 secure=os.getenv("MINIO_SECURE") == "true")


def _translate(error: Exception, action: str) -> StorageError:
    if isinstance(error, S3Error) and error.code in _NOT_FOUND:
        return StorageObjectNotFound(f"Object not found during {action}")
    logger.error("Object storage failed during %s: %s", action, error)
    return StorageError(f"Object storage failed during {action}")


class ObjectStorage:
    """Thin MinIO wrapper that turns client and network failures into StorageError."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def ensure_bucket(self, bucket: str) -> None:
        try:
            if self.client.bucket_exists(bucket):
                return
            self.client.make_bucket(bucket)
        except S3Error as error:
            if error.code not in _BUCKET_EXISTS:
                raise _translate(error, "bucket creation") from error
        except _FAILURES as error:
            raise _translate(error, "bucket creation") from error

    def upload(self, bucket: str, name: str, stream: BinaryIO, size: int, content_type: str) -> None:
        self.ensure_bucket(bucket)
        try:
            self.client.put_object(bucket, name, stream, size, content_type=content_type)
        except _FAILURES as error:
            raise _translate(error, "upload") from error

    def stat(self, bucket: str, name: str) -> ObjectInfo:
        try:
            info = self.client.stat_object(bucket, name)
        except _FAILURES as error:
            raise _translate(error, "stat") from error
        return ObjectInfo(size=info.size or 0,
                          content_type=getattr(info, "content_type", None) or "application/octet-stream")

    def open(self, bucket: str, name: str, offset: int = 0, length: int = 0) -> Any:
        """Open an object for streaming. Errors are raised here, before any bytes are sent."""
        try:
            return self.client.get_object(bucket, name, offset=offset, length=length)
        except _FAILURES as error:
            raise _translate(error, "download") from error

    def read(self, bucket: str, name: str) -> bytes:
        response = self.open(bucket, name)
        try:
            return response.read()
        except _FAILURES as error:
            raise _translate(error, "download") from error
        finally:
            response.close()
            response.release_conn()

    def remove(self, bucket: str, name: str) -> bool:
        """Delete an object. Failures are logged, not raised: cleanup must not fail the request."""
        try:
            self.client.remove_object(bucket, name)
            return True
        except _FAILURES as error:
            logger.warning("Could not delete %s/%s from object storage: %s", bucket, name, error)
            return False


def storage() -> ObjectStorage:
    return ObjectStorage(minio_client())
