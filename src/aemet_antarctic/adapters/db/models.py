"""The database schema as typed declarative models; Alembic migrates it.

Instants are `timestamptz`. The checks use PostgreSQL's explicit-zone `date_trunc` and `date_add`,
so they hold whatever the session's time zone.
"""

from datetime import datetime
from typing import Any, ClassVar, Final

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, MetaData, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Named constraints, so the migration and the models agree on every name.
NAMING: Final = {
    "pk": "pk_%(table_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
}
SOURCE_STATE_KEY: Final = 1


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map: ClassVar[dict[Any, Any]] = {datetime: DateTime(timezone=True)}


class Station(Base):
    """A supported station; `name` is AEMET's `nombre`, unknown until a first success."""

    __tablename__ = "stations"

    station_id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str | None]


class ObservationRow(Base):
    """One stored ten-minute reading; `ingested_at` changes only when a value does."""

    __tablename__ = "observations"

    station_id: Mapped[str] = mapped_column(ForeignKey(Station.station_id), primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(primary_key=True)
    temperature: Mapped[float | None]
    pressure: Mapped[float | None]
    wind_speed: Mapped[float | None]
    ingested_at: Mapped[datetime]


class StationMonth(Base):
    """Evidence of acquisition: a station's UTC month was checked up to `checked_until`."""

    __tablename__ = "station_months"
    __table_args__ = (
        CheckConstraint("month_start = date_trunc('month', month_start, 'UTC')", "month_start"),
        CheckConstraint(
            "checked_until > month_start"
            " AND checked_until <= date_add(month_start, interval '1 month', 'UTC')",
            "checked_until",
        ),
    )

    station_id: Mapped[str] = mapped_column(ForeignKey(Station.station_id), primary_key=True)
    month_start: Mapped[datetime] = mapped_column(primary_key=True)
    checked_until: Mapped[datetime]
    last_success_at: Mapped[datetime]


class SourceState(Base):
    """The single row of source-wide state: AEMET's requested cooldown, if any."""

    __tablename__ = "source_state"
    __table_args__ = (CheckConstraint(f"id = {SOURCE_STATE_KEY}", "single_row"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    upstream_not_before: Mapped[datetime | None]
