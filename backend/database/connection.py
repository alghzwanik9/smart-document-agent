"""The SQLAlchemy engine and its sessions. One `Database` per app, so tests can use a database of their own."""
from __future__ import annotations

import logging

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from database.models import Base, PersonRecord, normalize_arabic
from services.privacy import NATIONAL_ID_KEY_INFO, hash_national_id, national_id_key_fingerprint, wrap_national_id_hash

logger = logging.getLogger(__name__)

HASH_SCHEME_KEY = "national_id_hash_scheme"
PLAIN_SCHEME = "sha256"
KEYED_PREFIX = "hmac-sha256:"       # followed by the key's fingerprint


class NationalIdKeyMismatch(RuntimeError):
    """The database was hashed with a key the app is not given: every match would fail, so the app refuses to start."""


class Database:
    def __init__(self, url: str, national_id_key: str = ""):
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
        self._national_id_key = national_id_key
        self._sessions = sessionmaker(self.engine, expire_on_commit=False,
                                      info={NATIONAL_ID_KEY_INFO: national_id_key})

    def create_tables(self) -> None:
        Base.metadata.create_all(self.engine)
        stored_key = self._check_national_id_scheme()
        self._ensure_yahya_columns(stored_key)
        if self._national_id_key and stored_key != self._national_id_key:
            self._key_national_id_hashes()

    def _scheme(self) -> str | None:
        with self.engine.connect() as conn:
            return conn.execute(text("SELECT value FROM app_meta WHERE key = :k"), {"k": HASH_SCHEME_KEY}).scalar()

    def _check_national_id_scheme(self) -> str:
        """The key the stored hashes were made with ('' for bare sha256). A database keyed with another key, or keyed
        while no key is given, stops the start: new hashes would never meet the old ones. A database without a mark
        holds bare sha256 hashes (every version before the key)."""
        scheme = self._scheme() or PLAIN_SCHEME
        if scheme == PLAIN_SCHEME:
            if not self._national_id_key:
                logger.warning("NATIONAL_ID_HASH_KEY is not set: national IDs are stored as a plain sha256, which can "
                               "be reversed by trying every 10-digit number")
            return ""
        if not self._national_id_key:
            raise NationalIdKeyMismatch("This database stores national IDs with a keyed hash: set NATIONAL_ID_HASH_KEY "
                                        "to the key it was created with")
        if scheme != KEYED_PREFIX + national_id_key_fingerprint(self._national_id_key):
            raise NationalIdKeyMismatch("NATIONAL_ID_HASH_KEY is not the key this database was hashed with")
        return self._national_id_key

    def _key_national_id_hashes(self) -> None:
        """One-time move from bare sha256 hashes to keyed ones: every stored hash is wrapped, and the mark is written in
        the same transaction, so a crash leaves either all old or all new. Then a vacuum drops the old pages."""
        key = self._national_id_key
        changed = 0
        with self.engine.begin() as conn:
            for table, pk in (("person_records", "per_id"), ("document_intake_drafts", "id")):
                rows = conn.execute(text(f"SELECT {pk}, national_id_hash FROM {table} "
                                         "WHERE national_id_hash IS NOT NULL")).all()
                for row_id, digest in rows:
                    conn.execute(text(f"UPDATE {table} SET national_id_hash = :h WHERE {pk} = :id"),
                                 {"h": wrap_national_id_hash(digest, key), "id": row_id})
                changed += len(rows)
            conn.execute(text("DELETE FROM app_meta WHERE key = :k"), {"k": HASH_SCHEME_KEY})
            conn.execute(text("INSERT INTO app_meta (key, value) VALUES (:k, :v)"),
                         {"k": HASH_SCHEME_KEY, "v": KEYED_PREFIX + national_id_key_fingerprint(key)})
        logger.info("National-ID hashes moved to the keyed scheme: %d rows", changed)
        if changed:
            self._vacuum()

    def _vacuum(self) -> None:
        if self.engine.dialect.name == "sqlite":
            with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(text("VACUUM"))

    def _ensure_yahya_columns(self, stored_key: str = "") -> None:
        """Idempotently add new YMG columns to existing SQLite tables and backfill normalized_name."""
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
                if "policy_version" not in event_cols:
                    conn.execute(text("ALTER TABLE case_events ADD COLUMN policy_version TEXT"))
                if "document_id" not in event_cols:
                    conn.execute(text(
                        "ALTER TABLE case_events ADD COLUMN document_id INTEGER REFERENCES documents(id) ON DELETE SET NULL"
                    ))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_case_events_document_id ON case_events (document_id)"))

        if inspector.has_table("documents"):
            doc_cols = {col["name"] for col in inspector.get_columns("documents")}
            with self.engine.begin() as conn:
                if "file_sha256" not in doc_cols:
                    conn.execute(text("ALTER TABLE documents ADD COLUMN file_sha256 TEXT"))
                if "ocr_confidence" not in doc_cols:
                    conn.execute(text("ALTER TABLE documents ADD COLUMN ocr_confidence REAL"))
                if "review_flag" not in doc_cols:
                    conn.execute(text("ALTER TABLE documents ADD COLUMN review_flag BOOLEAN NOT NULL DEFAULT 0"))
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_documents_file_sha256 ON documents (file_sha256)"))

        if inspector.has_table("document_intake_drafts"):
            draft_cols = {col["name"] for col in inspector.get_columns("document_intake_drafts")}
            with self.engine.begin() as conn:
                if "policy_json" not in draft_cols:
                    conn.execute(text("ALTER TABLE document_intake_drafts ADD COLUMN policy_json TEXT"))
                if "national_id_hash" not in draft_cols:
                    conn.execute(text("ALTER TABLE document_intake_drafts ADD COLUMN national_id_hash TEXT"))
            if "national_id" in draft_cols:
                self._scrub_plain_national_ids(stored_key)

        if inspector.has_table("feedback_loop"):
            fb_cols = {col["name"] for col in inspector.get_columns("feedback_loop")}
            if "verified" not in fb_cols:
                with self.engine.begin() as conn:
                    conn.execute(text("ALTER TABLE feedback_loop ADD COLUMN verified BOOLEAN NOT NULL DEFAULT 1"))

    def _scrub_plain_national_ids(self, key: str = "") -> None:
        """Moves any national ID an older version stored as plain text in an intake draft into its hash (with the key the
        stored hashes use) and blanks the column, then vacuums so the old pages do not keep the digits. Nothing is left
        to do on the next start."""
        with self.engine.begin() as conn:
            rows = conn.execute(text("SELECT id, national_id FROM document_intake_drafts WHERE national_id IS NOT NULL")).all()
            for row_id, national_id in rows:
                conn.execute(
                    text("UPDATE document_intake_drafts SET national_id_hash = COALESCE(national_id_hash, :h), "
                         "national_id = NULL WHERE id = :id"),
                    {"h": hash_national_id(national_id, key), "id": row_id},
                )
        if rows:
            self._vacuum()

    def session(self) -> Session:
        return self._sessions()

    def dispose(self) -> None:
        self.engine.dispose()
