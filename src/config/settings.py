import os
import time


def now() -> int:
    return int(time.time())


def base_url() -> str:
    return os.getenv("BASE_URL", "http://localhost:8000").rstrip("/")
