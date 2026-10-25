"""Connection ownership and transaction boundaries belong to app.migrations."""

from alembic import context

from app.models.database import Base

connection = context.config.attributes.get("connection")
if connection is None:
    raise RuntimeError("Use python apps/api/migrate.py upgrade (online migrations only).")

context.configure(
    connection=connection,
    target_metadata=Base.metadata,
    transactional_ddl=True,
    render_as_batch=connection.dialect.name == "sqlite",
    compare_type=True,
)
with context.begin_transaction():
    context.run_migrations()
