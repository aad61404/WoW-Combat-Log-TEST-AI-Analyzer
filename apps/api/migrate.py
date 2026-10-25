"""Run from the repository root: python apps/api/migrate.py upgrade|current|check."""

import argparse
import asyncio

from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings
from app.migrations import current_revisions, require_current_schema, upgrade_database


async def run(args):
    engine = create_async_engine(settings.database_url)
    try:
        if args.action == "upgrade":
            await upgrade_database(engine, adopt_legacy=args.adopt_legacy)
        async with engine.connect() as connection:
            if args.action in ("upgrade", "check"):
                await connection.run_sync(require_current_schema)
            revisions = await connection.run_sync(current_revisions)
            print("Database revision: " + (", ".join(revisions) or "unversioned"))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["upgrade", "current", "check"])
    parser.add_argument(
        "--adopt-legacy",
        action="store_true",
        help="Adopt a verified pre-Alembic schema after backup",
    )
    arguments = parser.parse_args()
    try:
        asyncio.run(run(arguments))
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")
    except Exception as exc:  # noqa: BLE001 - CLI boundary must redact all driver errors.
        # Driver errors may embed credentials/connection strings; never echo them.
        parser.exit(
            1,
            f"Migration failed ({type(exc).__name__}); check database connectivity/configuration.\n",
        )
