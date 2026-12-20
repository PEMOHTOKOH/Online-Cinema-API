from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, select, text

from src.database import session as database
from src.database.models import Base, User, UserGroup


def fresh(tmp_path, monkeypatch, name="migrations.sqlite3"):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / name))
    monkeypatch.setattr(database, "_migrated", set())
    return database.engines()[0]


def test_migrations_match_the_models(tmp_path, monkeypatch):
    engine = fresh(tmp_path, monkeypatch)
    database.initialize()
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"render_as_batch": True, "compare_type": True})
        assert compare_metadata(context, Base.metadata) == []
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0001"
    with database.session_scope() as db:
        assert list(db.scalars(select(UserGroup.name).order_by(UserGroup.id))) == ["USER", "MODERATOR", "ADMIN"]


def test_downgrade_and_upgrade_again(tmp_path, monkeypatch):
    engine = fresh(tmp_path, monkeypatch)
    database.initialize()
    config = database.alembic_config()
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "base")
    assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    assert "movies" in inspect(engine).get_table_names()


def test_database_created_before_migrations_is_adopted_without_data_loss(tmp_path, monkeypatch):
    engine = fresh(tmp_path, monkeypatch)
    Base.metadata.create_all(engine)  # how the previous version created tables
    with database.session_scope(write=True) as db:
        db.add(UserGroup(id=1, name="USER"))
        db.add(User(email="kept@example.com", hashed_password="x"))
    database.initialize()
    with database.session_scope() as db:
        assert db.scalar(select(User.email)) == "kept@example.com"
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0001"
