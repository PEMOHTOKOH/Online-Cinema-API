import os

from minio import Minio


def storage() -> Minio:
    return Minio(os.getenv("MINIO_ENDPOINT", "localhost:9000"),
                 access_key=os.getenv("MINIO_ROOT_USER"), secret_key=os.getenv("MINIO_ROOT_PASSWORD"),
                 secure=os.getenv("MINIO_SECURE") == "true")
