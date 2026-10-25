"""Scope report identity by WCL site; quarantine unknown historical sites."""

import sqlalchemy as sa
from alembic import op

revision = "0002_report_site"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade():
    # SQLite can add the column and replace indexes without rebuilding a parent
    # table. Avoid batch table copies that could cascade-delete child records.
    op.add_column(
        "reports", sa.Column("site", sa.String(16), nullable=False, server_default="legacy")
    )
    op.drop_index("ix_reports_code", table_name="reports")
    op.create_index("ix_reports_code", "reports", ["code"], unique=False)
    # A named unique index is equivalent here on both supported engines and
    # does not require SQLite table recreation.
    op.create_index("uq_reports_site_code", "reports", ["site", "code"], unique=True)

    reports = sa.table(
        "reports",
        sa.column("id", sa.Integer),
        sa.column("code", sa.String),
        sa.column("site", sa.String),
    )
    snapshots = sa.table(
        "demo_snapshots", sa.column("report_id", sa.Integer), sa.column("payload", sa.JSON)
    )
    for row in op.get_bind().execute(sa.select(snapshots.c.report_id, snapshots.c.payload)):
        payload = row.payload
        if not isinstance(payload, dict):
            continue
        result = payload.get("analysis", {})
        report = result.get("report", {}) if isinstance(result, dict) else {}
        if (
            payload.get("data_origin") == "fixture"
            and isinstance(report, dict)
            and result.get("demo") is True
            and report.get("code") == "demo"
            and report.get("site") == "retail"
        ):
            op.execute(
                reports.update()
                .where(reports.c.id == row.report_id, reports.c.code == "demo")
                .values(site="retail")
            )


def downgrade():
    raise RuntimeError(
        "Cannot safely merge report sites back into a code-only identity. Restore a verified backup."
    )
