"""Explicit, transactional Alembic upgrades and a read-only startup gate."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine


def migration_config() -> Config:
    return Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))


def current_revisions(connection: Connection) -> tuple[str, ...]:
    return MigrationContext.configure(connection).get_current_heads()


def require_current_schema(connection: Connection) -> None:
    expected = set(ScriptDirectory.from_config(migration_config()).get_heads())
    if set(current_revisions(connection)) != expected:
        raise RuntimeError(
            "Database schema is not current. Back up existing data, then run "
            "python apps/api/migrate.py upgrade. Unversioned databases need --adopt-legacy."
        )


async def upgrade_database(engine: AsyncEngine, *, adopt_legacy: bool = False) -> None:
    async with engine.connect() as connection, connection.begin():
        if engine.dialect.name == "sqlite":
            # Start a physical transaction before DDL (including older sqlite3
            # transaction-control modes). No foreign-key disabling/table copies.
            await connection.execute(text("BEGIN IMMEDIATE"))
        elif engine.dialect.name == "postgresql":
            # Serialize migration runners, not ordinary report requests.
            await connection.execute(text("SELECT pg_advisory_xact_lock(20261022, 1)"))
        else:
            raise RuntimeError("Migrations support PostgreSQL and SQLite only.")

        def run(sync_connection: Connection) -> None:
            config = migration_config()
            config.attributes["connection"] = sync_connection
            config.attributes["adopt_legacy"] = adopt_legacy
            command.upgrade(config, "head")
            if (
                engine.dialect.name == "sqlite"
                and sync_connection.execute(text("PRAGMA foreign_key_check")).first()
            ):
                raise RuntimeError("Foreign key validation failed; migration rolled back.")

        await connection.run_sync(run)
