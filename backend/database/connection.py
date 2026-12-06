"""The SQLAlchemy engine and its sessions. One `Database` per app, so tests can use a database of their own."""
from __future__ import annotations

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from database.models import Base, PersonRecord, normalize_arabic


class Database:
    def __init__(self, url: str):
        sqlite = url.startswith("sqlite")
        # Background tasks run in other threads than the request that started them.
        self.engine = create_engine(url, connect_args={"check_same_thread": False} if sqlite else {})
        if sqlite:
            is_memory = ":memory:" in url

            @event.listens_for(self.engine, "connect")
            def _enable_foreign_keys(dbapi_connection, _record):   # ON DELETE CASCADE needs it in SQLite
                dbapi_connection.execute("PRAGMA foreign_keys=ON")
                dbapi_connection.execute("PRAGMA busy_timeout=5000")
                if not is_memory:
                    dbapi_connection.execute("PRAGMA journal_mode=WAL")
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    def create_tables(self) -> None:
        Base.metadata.create_all(self.engine)
        self._ensure_yahya_columns()

    def _ensure_yahya_columns(self) -> None:
        """Idempotently add new Yahya columns to existing SQLite tables and backfill normalized_name."""
        inspector = inspect(self.engine)
        if inspector.has_table("person_records"):
            person_cols = {col["name"] for col in inspector.get_columns("person_records")}
            if "normalized_name" not in person_cols:
                with self.engine.begin() as conn:
                    conn.execute(text("ALTER TABLE person_records ADD COLUMN normalized_name TEXT"))
                    conn.execute(
                        text("CREATE INDEX IF NOT EXISTS ix_person_records_normalized_name ON person_records (normalized_name)")
                    )
                with self.session() as session:
                    rows = session.query(PersonRecord).filter(PersonRecord.normalized_name.is_(None)).all()
                    for person in rows:
                        person.normalized_name = normalize_arabic(person.full_name)
                    if rows:
                        session.commit()

        if inspector.has_table("case_events"):
            event_cols = {col["name"] for col in inspector.get_columns("case_events")}
            with self.engine.begin() as conn:
                if "actor" not in event_cols:
                    conn.execute(text("ALTER TABLE case_events ADD COLUMN actor TEXT NOT NULL DEFAULT 'human'"))
                if "confidence" not in event_cols:
                    conn.execute(text("ALTER TABLE case_events ADD COLUMN confidence REAL"))

        if inspector.has_table("feedback_loop"):
            fb_cols = {col["name"] for col in inspector.get_columns("feedback_loop")}
            if "verified" not in fb_cols:
                with self.engine.begin() as conn:
                    conn.execute(text("ALTER TABLE feedback_loop ADD COLUMN verified BOOLEAN NOT NULL DEFAULT 1"))

    def session(self) -> Session:
        return self._sessions()

    def dispose(self) -> None:
        self.engine.dispose()
