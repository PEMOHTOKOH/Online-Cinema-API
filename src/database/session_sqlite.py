import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends

from ..config.http import fail


@contextmanager
def connect(*, write: bool = False) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(os.getenv("DATABASE_PATH", "cinema.sqlite3"), timeout=20,
                                 check_same_thread=False, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.create_function("casefold", 1, str.casefold, deterministic=True)
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        if write:
            connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize() -> None:
    with connect() as db:
        db.execute("PRAGMA journal_mode = WAL")
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        db.executescript("BEGIN IMMEDIATE;\n" + schema + "\nCOMMIT;")


def read_db() -> Iterator[sqlite3.Connection]:
    with connect() as db:
        yield db


def found(row: sqlite3.Row | None, message: str = "Not found") -> sqlite3.Row:
    if row is None:
        raise fail(404, message)
    return row


DB = Annotated[sqlite3.Connection, Depends(read_db)]
