"""Database engine, session management, transaction helpers, and schema checks."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, declarative_base, sessionmaker

# Load environment variables from backend/.env
ENV_FILE = Path(__file__).resolve().parent / ".env"
load_dotenv(ENV_FILE)

# PostgreSQL connection URL (falls back to local SQLite when PostgreSQL is not configured)
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./sentra.db")

connect_args = {}
if DATABASE_URL.startswith("sqlite"):
    connect_args["check_same_thread"] = False

engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
)

# Database session factory
SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)

# Base class for SQLAlchemy models
Base = declarative_base()


def get_db() -> Iterator[Session]:
    """FastAPI dependency yielding a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def db_transaction(db: Session) -> Iterator[Session]:
    """Explicit transaction helper that commits on success and rolls back on error."""
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise


def ensure_schema_compatibility(target_engine=engine) -> None:
    """Safely add newly introduced nullable columns on existing SQLite/PostgreSQL tables."""
    inspector = inspect(target_engine)
    if "events" in inspector.get_table_names():
        existing_cols = {col["name"] for col in inspector.get_columns("events")}
        migrations = {
            "legacy_source": "ALTER TABLE events ADD COLUMN legacy_source VARCHAR(100)",
            "room_id": "ALTER TABLE events ADD COLUMN room_id INTEGER",
            "severity": "ALTER TABLE events ADD COLUMN severity VARCHAR(20) DEFAULT 'normal'",
            "confidence": "ALTER TABLE events ADD COLUMN confidence FLOAT",
            "snapshot_path": "ALTER TABLE events ADD COLUMN snapshot_path VARCHAR(255)",
        }
        with target_engine.begin() as conn:
            for col_name, ddl in migrations.items():
                if col_name not in existing_cols:
                    conn.execute(text(ddl))

            # Ensure indexes exist even when the events table predates SQLAlchemy index definitions.
            index_ddls = (
                "CREATE INDEX IF NOT EXISTS ix_events_event_type ON events (event_type)",
                "CREATE INDEX IF NOT EXISTS ix_events_timestamp ON events (timestamp)",
                "CREATE INDEX IF NOT EXISTS ix_events_room_id ON events (room_id)",
                "CREATE INDEX IF NOT EXISTS ix_events_type_ts ON events (event_type, timestamp)",
                "CREATE INDEX IF NOT EXISTS ix_events_room_ts ON events (room_id, timestamp)",
            )
            for idx_ddl in index_ddls:
                conn.execute(text(idx_ddl))
