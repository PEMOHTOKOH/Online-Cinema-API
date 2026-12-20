import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any, TypeVar

from fastapi import Depends
from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from src.config.http import fail
from src.database.models import Base, UserGroup

T = TypeVar("T")

_engines: dict[str, tuple[Engine, Engine]] = {}
_lock = threading.Lock()


def database_url() -> str:
    return os.getenv("DATABASE_URL") or f"sqlite:///{os.getenv('DATABASE_PATH', 'cinema.sqlite3')}"


def _lower(value: object) -> object:
    return value.lower() if isinstance(value, str) else value


def _configure_sqlite(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def on_connect(dbapi_connection: Any, _: Any) -> None:
        # Let SQLAlchemy emit BEGIN itself so write sessions can take the lock up front.
        dbapi_connection.isolation_level = None
        # SQLite's built-in lower() only folds ASCII; this keeps lower()/ILIKE correct for any language.
        dbapi_connection.create_function("lower", 1, _lower, deterministic=True)
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.close()

    @event.listens_for(engine, "begin")
    def on_begin(connection: Any) -> None:
        immediate = connection.get_execution_options().get("sqlite_immediate", False)
        connection.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")


def engines() -> tuple[Engine, Engine]:
    """Return (read, write) engines for the current DATABASE_URL, sharing one pool."""
    url = database_url()
    with _lock:
        if url not in _engines:
            sqlite = url.startswith("sqlite")
            engine = create_engine(url, connect_args={"timeout": 20, "check_same_thread": False} if sqlite else {})
            if sqlite:
                _configure_sqlite(engine)
            _engines[url] = (engine, engine.execution_options(sqlite_immediate=True))
        return _engines[url]


def initialize() -> None:
    read_engine, _ = engines()
    Base.metadata.create_all(read_engine)
    with session_scope(write=True) as db:
        existing = set(db.scalars(select(UserGroup.id)))
        db.add_all(UserGroup(id=group_id, name=name)
                   for group_id, name in ((1, "USER"), (2, "MODERATOR"), (3, "ADMIN")) if group_id not in existing)


@contextmanager
def session_scope(*, write: bool = False) -> Iterator[Session]:
    """Open a short unit of work. Write sessions lock the SQLite database as soon as they start."""
    read_engine, write_engine = engines()
    factory = sessionmaker(bind=write_engine if write else read_engine, expire_on_commit=False)
    with factory() as session:
        try:
            if write:
                session.connection()
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise


def get_db() -> Iterator[Session]:
    with session_scope() as session:
        yield session


def found(row: T | None, message: str = "Not found") -> T:
    if row is None:
        raise fail(404, message)
    return row


DB = Annotated[Session, Depends(get_db)]
