"""Migration tests exercise frozen legacy schemas, not just current create_all."""

import os
import re
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.migrations import (
    current_revisions,
    migration_config,
    require_current_schema,
    upgrade_database,
)
from app.models.database import Base
from app.models.schemas import DemoSnapshot, WCLSite
from app.repositories.reports import ReportRepository
from app.routers.demo import demo_analysis, demo_combat_data


def baseline():
    return (
        ScriptDirectory.from_config(migration_config())
        .get_revision("0001_baseline")
        .module.legacy_metadata()
    )


@pytest.fixture(params=["sqlite"] + (["postgresql"] if os.getenv("TEST_POSTGRES_URL") else []))
async def engine(tmp_path, request):
    owner = None
    schema = None
    if request.param == "postgresql":
        # All test data lives in a newly allocated schema, never public.
        schema = "migration_test_" + uuid4().hex
        owner = create_async_engine(os.environ["TEST_POSTGRES_URL"])
        async with owner.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(
            os.environ["TEST_POSTGRES_URL"],
            connect_args={"server_settings": {"search_path": schema}},
        )
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'migration.db'}")

        @event.listens_for(engine.sync_engine, "connect")
        def enforce_foreign_keys(connection, record):
            connection.execute("PRAGMA foreign_keys=ON")

    try:
        yield engine
    finally:
        await engine.dispose()
        if owner is not None:
            # Delete only this test's randomly generated, validated schema.
            assert re.fullmatch(r"migration_test_[0-9a-f]{32}", schema)
            async with owner.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await owner.dispose()


async def seed_legacy(engine, *, snapshots=True):
    metadata = baseline()
    snapshot = DemoSnapshot(analysis=demo_analysis(1), combat_data=demo_combat_data(1))
    async with engine.begin() as connection:
        await connection.run_sync(metadata.create_all)
        for report_id, code in [(1, "demo"), (2, "AbCdEfGh12345678")]:
            await connection.execute(
                metadata.tables["reports"]
                .insert()
                .values(
                    id=report_id,
                    code=code,
                    title="Original title",
                    owner="Synthetic owner",
                    start_time=1000,
                    end_time=2000,
                    imported_at=datetime.now(UTC),
                )
            )
            await connection.execute(
                metadata.tables["fights"]
                .insert()
                .values(
                    id=report_id,
                    report_id=report_id,
                    wcl_fight_id=1,
                    name="Synthetic boss",
                    start_time=0,
                    end_time=1000,
                    kill=False,
                    encounter_id=42,
                )
            )
            await connection.execute(
                metadata.tables["actors"]
                .insert()
                .values(
                    id=report_id,
                    report_id=report_id,
                    wcl_actor_id=1,
                    name="Synthetic player",
                    type="Player",
                    sub_type="Mage",
                )
            )
        if snapshots:
            await connection.execute(
                metadata.tables["demo_snapshots"]
                .insert()
                .values(
                    report_id=1,
                    payload=snapshot.model_dump(mode="json"),
                )
            )
        else:
            await connection.run_sync(metadata.tables["demo_snapshots"].drop)
    return snapshot


@pytest.mark.asyncio
async def test_fresh_upgrade_idempotence_and_model_parity(engine):
    async with engine.connect() as connection:
        with pytest.raises(RuntimeError, match="not current"):
            await connection.run_sync(require_current_schema)
    await upgrade_database(engine)
    await upgrade_database(engine)
    async with engine.connect() as connection:
        await connection.run_sync(require_current_schema)
        assert await connection.run_sync(current_revisions) == ("0002_report_site",)
        differences = await connection.run_sync(
            lambda c: compare_metadata(MigrationContext.configure(c), Base.metadata)
        )
        assert differences == []


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshots", [True, False])
async def test_adopt_legacy_preserves_records_and_quarantines_unknown_sites(engine, snapshots):
    original = await seed_legacy(engine, snapshots=snapshots)
    with pytest.raises(RuntimeError, match="adopt-legacy"):
        await upgrade_database(engine)
    # Refusal must not stamp a revision or add a column.
    async with engine.connect() as connection:
        assert await connection.run_sync(current_revisions) == ()
        columns = await connection.run_sync(lambda c: inspect(c).get_columns("reports"))
        assert "site" not in {column["name"] for column in columns}
    await upgrade_database(engine, adopt_legacy=True)
    await upgrade_database(engine)
    async with engine.connect() as connection:
        rows = (
            await connection.execute(text("SELECT id, code, site, title FROM reports ORDER BY id"))
        ).all()
        assert rows == [
            (1, "demo", "retail" if snapshots else "legacy", "Original title"),
            (2, "AbCdEfGh12345678", "legacy", "Original title"),
        ]
        assert (
            await connection.execute(text("SELECT id, report_id FROM fights ORDER BY id"))
        ).all() == [(1, 1), (2, 2)]
        assert (
            await connection.execute(text("SELECT id, report_id FROM actors ORDER BY id"))
        ).all() == [(1, 1), (2, 2)]
        if engine.dialect.name == "sqlite":
            assert not (await connection.execute(text("PRAGMA foreign_key_check"))).all()
    async with async_sessionmaker(engine)() as session:
        repository = ReportRepository(session)
        for site in WCLSite:
            assert await repository.get("AbCdEfGh12345678", site) is None
        stored = await repository.get_demo()
        if snapshots:
            assert stored.combat_data == original.combat_data
            assert stored.analysis == original.analysis
        else:
            assert stored is None


@pytest.mark.asyncio
async def test_unknown_schema_is_not_stamped(engine):
    await seed_legacy(engine)
    async with engine.begin() as connection:
        await connection.execute(text("ALTER TABLE reports ADD COLUMN unexpected TEXT"))
    with pytest.raises(RuntimeError, match="Unexpected legacy columns"):
        await upgrade_database(engine, adopt_legacy=True)
    async with engine.connect() as connection:
        assert await connection.run_sync(current_revisions) == ()
        assert (await connection.execute(text("SELECT count(*) FROM reports"))).scalar_one() == 2


@pytest.mark.asyncio
async def test_partial_schema_refuses_adoption(engine):
    metadata = baseline()
    async with engine.begin() as connection:
        await connection.run_sync(metadata.tables["reports"].create)
    with pytest.raises(RuntimeError, match="Partial legacy schema"):
        await upgrade_database(engine, adopt_legacy=True)


@pytest.mark.asyncio
async def test_failed_second_revision_rolls_back_schema_and_version(engine, monkeypatch):
    await seed_legacy(engine)
    original_execute = engine.sync_engine.dialect.do_execute

    def fail_unique_index(cursor, statement, parameters, context=None):
        if "CREATE UNIQUE INDEX uq_reports_site_code" in statement:
            raise RuntimeError("simulated DDL failure")
        return original_execute(cursor, statement, parameters, context)

    monkeypatch.setattr(engine.sync_engine.dialect, "do_execute", fail_unique_index)
    with pytest.raises(RuntimeError, match="simulated DDL failure"):
        await upgrade_database(engine, adopt_legacy=True)
    async with engine.connect() as connection:
        assert await connection.run_sync(current_revisions) == ()
        columns = await connection.run_sync(lambda c: inspect(c).get_columns("reports"))
        assert "site" not in {column["name"] for column in columns}
        indexes = await connection.run_sync(lambda c: inspect(c).get_indexes("reports"))
        assert any(i["name"] == "ix_reports_code" and i["unique"] for i in indexes)
        assert (
            await connection.execute(text("SELECT count(*) FROM demo_snapshots"))
        ).scalar_one() == 1
