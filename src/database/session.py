import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any, TypeVar

from fastapi import Depends
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, event, inspect
from sqlalchemy.orm import Session, sessionmaker

from src.config.http import fail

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


ROOT = Path(__file__).resolve().parents[2]
INITIAL_REVISION = "0001"
_migrated: set[str] = set()


def alembic_config() -> Config:
    config = Config(str(ROOT / "alembic.ini")) if (ROOT / "alembic.ini").exists() else Config()
    config.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
    config.attributes["configure_logger"] = False
    return config


def initialize() -> None:
    """Bring the database schema up to date with Alembic migrations (once per process and URL)."""
    url = database_url()
    if url in _migrated:
        return
    _, write_engine = engines()
    config = alembic_config()
    # BEGIN IMMEDIATE on SQLite: two processes starting at once cannot run migrations concurrently.
    with write_engine.begin() as connection:
        tables = set(inspect(connection).get_table_names())
        config.attributes["connection"] = connection
        if "users" in tables and "alembic_version" not in tables:
            # Database created by create_all before migrations existed: adopt it as the baseline.
            command.stamp(config, INITIAL_REVISION)
        command.upgrade(config, "head")
    _migrated.add(url)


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
