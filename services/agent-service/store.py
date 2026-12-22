"""Long-term memory: plan adjustments and the cases passed to an agronomist."""

from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, Float, MetaData, String, Table, create_engine, delete, insert, select
from sqlalchemy.engine import Engine, make_url

metadata = MetaData()
adjustments = Table(
    "plan_adjustments", metadata,
    Column("farm_id", String, primary_key=True),
    Column("plot_id", String, primary_key=True),
    Column("percent", Float, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
escalations = Table(
    "escalations", metadata,
    Column("id", String, primary_key=True),
    Column("farm_id", String, nullable=False),
    Column("thread_id", String, nullable=False),
    Column("urgency", String, nullable=False),
    Column("reason", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


def make_engine(url: str) -> Engine:
    parsed = make_url(url)
    if parsed.drivername == "postgresql":
        parsed = parsed.set(drivername="postgresql+psycopg")
    return create_engine(parsed, pool_pre_ping=True)


class Store:
    def __init__(self, engine: Engine):
        self.engine = engine
        metadata.create_all(engine)

    def get_adjustment(self, farm_id: str, plot_id: str) -> float:
        with self.engine.connect() as connection:
            value = connection.execute(select(adjustments.c.percent).where(
                adjustments.c.farm_id == farm_id, adjustments.c.plot_id == plot_id)).scalar()
        return 0.0 if value is None else value

    def set_adjustment(self, farm_id: str, plot_id: str, percent: float) -> None:
        match = (adjustments.c.farm_id == farm_id) & (adjustments.c.plot_id == plot_id)
        with self.engine.begin() as connection:
            connection.execute(delete(adjustments).where(match))
            if percent:  # 0 removes the adjustment
                connection.execute(insert(adjustments).values(
                    farm_id=farm_id, plot_id=plot_id, percent=percent,
                    updated_at=datetime.now(UTC)))

    def add_escalation(self, case_id: str, farm_id: str, thread_id: str,
                       urgency: str, reason: str) -> None:
        with self.engine.begin() as connection:
            connection.execute(insert(escalations).values(
                id=case_id, farm_id=farm_id, thread_id=thread_id, urgency=urgency,
                reason=reason, created_at=datetime.now(UTC)))

    def list_escalations(self, farm_id: str) -> list[dict]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(escalations).where(
                escalations.c.farm_id == farm_id).order_by(escalations.c.created_at))
            return [dict(row._mapping) for row in rows]
