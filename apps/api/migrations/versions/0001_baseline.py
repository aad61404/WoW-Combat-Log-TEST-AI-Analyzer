"""Freeze the pre-migration schema, or explicitly adopt a matching legacy DB."""

import sqlalchemy as sa
from alembic import context, op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def legacy_metadata():
    # Frozen schema: do not import the application's evolving ORM models here.
    metadata = sa.MetaData()
    sa.Table(
        "reports",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("code", sa.String(16), nullable=False, unique=True, index=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("owner", sa.String(255), nullable=False),
        sa.Column("start_time", sa.BigInteger, nullable=False),
        sa.Column("end_time", sa.BigInteger, nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
    )
    sa.Table(
        "fights",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "report_id", sa.Integer, sa.ForeignKey("reports.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("wcl_fight_id", sa.Integer, nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("start_time", sa.BigInteger, nullable=False),
        sa.Column("end_time", sa.BigInteger, nullable=False),
        sa.Column("kill", sa.Boolean, nullable=False),
        sa.Column("difficulty", sa.Integer),
        sa.Column("encounter_id", sa.Integer, nullable=False, index=True),
        sa.Column("fight_percentage", sa.Float),
        sa.Column("boss_percentage", sa.Float),
        sa.UniqueConstraint("report_id", "wcl_fight_id"),
    )
    sa.Table(
        "actors",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "report_id", sa.Integer, sa.ForeignKey("reports.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("wcl_actor_id", sa.Integer, nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("type", sa.String(50), nullable=False),
        sa.Column("sub_type", sa.String(100), nullable=False),
        sa.Column("server", sa.String(255)),
        sa.UniqueConstraint("report_id", "wcl_actor_id"),
    )
    sa.Table(
        "demo_snapshots",
        metadata,
        sa.Column(
            "report_id",
            sa.Integer,
            sa.ForeignKey("reports.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("payload", sa.JSON, nullable=False),
    )
    return metadata


def validate_legacy(connection, metadata, existing):
    inspector = sa.inspect(connection)
    if not {"reports", "fights", "actors"}.issubset(existing):
        raise RuntimeError("Partial legacy schema; restore or inspect before adoption.")
    for name in existing & metadata.tables.keys():
        table = metadata.tables[name]
        columns = {column["name"]: column for column in inspector.get_columns(name)}
        if columns.keys() != set(table.columns.keys()):
            raise RuntimeError(f"Unexpected legacy columns in {name}; refusing to stamp.")
        for column in table.columns:
            actual = columns[column.name]
            actual_type = actual["type"].as_generic()
            expected_type = type(column.type.as_generic())
            # PostgreSQL reflects Float as Double, a Float subclass.
            same_type = type(actual_type) is expected_type or (
                expected_type is sa.Float and isinstance(actual_type, sa.Float)
            )
            if (
                not same_type
                or actual["nullable"] != column.nullable
                or getattr(actual["type"], "length", None) != getattr(column.type, "length", None)
            ):
                raise RuntimeError(f"Unexpected legacy column definition: {name}.{column.name}")
        if inspector.get_pk_constraint(name)["constrained_columns"] != [
            c.name for c in table.primary_key
        ]:
            raise RuntimeError(f"Unexpected primary key in {name}")
        unique_sets = {
            tuple(item["column_names"]) for item in inspector.get_unique_constraints(name)
        } | {tuple(item["column_names"]) for item in inspector.get_indexes(name) if item["unique"]}
        required = {
            "reports": ("code",),
            "fights": ("report_id", "wcl_fight_id"),
            "actors": ("report_id", "wcl_actor_id"),
        }.get(name)
        if required and required not in unique_sets:
            raise RuntimeError(f"Missing legacy uniqueness in {name}")
        if name == "reports":
            indexes = inspector.get_indexes(name)
            if (
                inspector.get_unique_constraints(name)
                or not any(
                    i["name"] == "ix_reports_code" and i["unique"] and i["column_names"] == ["code"]
                    for i in indexes
                )
                or any(i["unique"] and i["name"] != "ix_reports_code" for i in indexes)
            ):
                raise RuntimeError("Unexpected reports uniqueness; inspect before adoption.")
        if name != "reports":
            foreign_keys = inspector.get_foreign_keys(name)
            if not any(
                fk["constrained_columns"] == ["report_id"]
                and fk["referred_table"] == "reports"
                and fk["referred_columns"] == ["id"]
                and fk.get("options", {}).get("ondelete", "").upper() == "CASCADE"
                for fk in foreign_keys
            ):
                raise RuntimeError(f"Missing legacy report foreign key in {name}")


def upgrade():
    connection = op.get_bind()
    metadata = legacy_metadata()
    existing = set(sa.inspect(connection).get_table_names()) & metadata.tables.keys()
    if existing:
        if not context.config.attributes.get("adopt_legacy"):
            raise RuntimeError(
                "Unversioned database: back up first, then run migrate.py upgrade --adopt-legacy."
            )
        validate_legacy(connection, metadata, existing)
    metadata.create_all(connection)


def downgrade():
    raise RuntimeError(
        "Forward-only migration: restore a verified backup instead of dropping data."
    )
