"""Create the stations, observations, ledger and source state tables; seed the fixed rows.

Revision ID: 0001
Revises:
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    stations = op.create_table(
        "stations",
        sa.Column("station_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("station_id", name=op.f("pk_stations")),
    )
    op.create_table(
        "observations",
        sa.Column("station_id", sa.String(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("temperature", sa.Float(), nullable=True),
        sa.Column("pressure", sa.Float(), nullable=True),
        sa.Column("wind_speed", sa.Float(), nullable=True),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["station_id"], ["stations.station_id"], name=op.f("fk_observations_station_id")
        ),
        sa.PrimaryKeyConstraint("station_id", "observed_at", name=op.f("pk_observations")),
    )
    op.create_table(
        "station_months",
        sa.Column("station_id", sa.String(), nullable=False),
        sa.Column("month_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checked_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "month_start = date_trunc('month', month_start, 'UTC')",
            name=op.f("ck_station_months_month_start"),
        ),
        sa.CheckConstraint(
            "checked_until > month_start"
            " AND checked_until <= date_add(month_start, interval '1 month', 'UTC')",
            name=op.f("ck_station_months_checked_until"),
        ),
        sa.ForeignKeyConstraint(
            ["station_id"], ["stations.station_id"], name=op.f("fk_station_months_station_id")
        ),
        sa.PrimaryKeyConstraint("station_id", "month_start", name=op.f("pk_station_months")),
    )
    source_state = op.create_table(
        "source_state",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("upstream_not_before", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("id = 1", name=op.f("ck_source_state_single_row")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_source_state")),
    )
    # The fixed rows: literal values, so the revision never changes with the code.
    op.bulk_insert(stations, [{"station_id": "89064"}, {"station_id": "89070"}])
    op.bulk_insert(source_state, [{"id": 1}])


def downgrade() -> None:
    op.drop_table("source_state")
    op.drop_table("station_months")
    op.drop_table("observations")
    op.drop_table("stations")
