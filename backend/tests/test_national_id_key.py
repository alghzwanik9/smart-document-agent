"""Step 10: national IDs are hashed with a secret key (HMAC over their sha256), stored bare hashes are moved to the key
once at startup, and a database never runs with a key other than the one it was hashed with."""
from __future__ import annotations

import dataclasses
import hashlib
import hmac
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from core.config import Settings, load_settings
from core.schemas import IntakeDraftExtraction
from database.connection import Database, NationalIdKeyMismatch
from database.models import AppMeta, Document, DocumentIntakeDraft, PersonRecord
from main import create_app
from services.privacy import hash_national_id, wrap_national_id_hash
from tests.conftest import API_KEY, HEADERS, FakeExtractor
from tests.test_documents_api import _non_tabular_docx_bytes

ROOT = Path(__file__).resolve().parents[2]
NID = "1098765432"
KEY = "k" * 64
OTHER_KEY = "o" * 64
BARE = hashlib.sha256(NID.encode()).hexdigest()
KEYED = hmac.new(KEY.encode(), BARE.encode(), hashlib.sha256).hexdigest()


@pytest.fixture
def keyed_settings(settings):
    return dataclasses.replace(settings, national_id_hash_key=KEY)


@pytest.fixture
def keyed_client(keyed_settings):
    with TestClient(create_app(keyed_settings, extractor=FakeExtractor(drafts=[]))) as client:
        yield client


def open_db(path: Path, key: str = "") -> Database:
    database = Database(f"sqlite:///{path}", key)
    database.create_tables()
    return database


# ---------------------------------------------------------------------- settings and the hash itself
def test_the_key_comes_from_the_environment_and_a_short_one_is_refused():
    assert load_settings({}).national_id_hash_key == ""
    assert load_settings({"NATIONAL_ID_HASH_KEY": f"  {KEY}  "}).national_id_hash_key == KEY
    with pytest.raises(ValueError, match="NATIONAL_ID_HASH_KEY"):
        load_settings({"NATIONAL_ID_HASH_KEY": "too-short"})


def test_the_key_never_shows_in_the_settings_repr():
    assert KEY not in repr(load_settings({"NATIONAL_ID_HASH_KEY": KEY}))


def test_the_keyed_hash_wraps_the_bare_sha256_so_old_rows_can_be_moved_without_the_id():
    assert hash_national_id(NID) == BARE
    assert hash_national_id(NID, KEY) == KEYED == wrap_national_id_hash(BARE, KEY)
    assert hash_national_id(NID, KEY) != hash_national_id(NID, OTHER_KEY)
    assert hash_national_id("  ", KEY) is None


# ---------------------------------------------------------------------- the API with a key
def test_a_new_person_is_stored_with_the_keyed_hash_and_found_again_by_the_id(keyed_client):
    reply = keyed_client.post("/yahya/cases", json={"full_name": "فلان الفلاني", "subject": "موضوع",
                                                    "national_id": NID}, headers=HEADERS)
    assert reply.status_code == 201
    with keyed_client.app.state.db.session() as session:
        assert session.scalar(select(PersonRecord.national_id_hash)) == KEYED

    by_id = keyed_client.post("/yahya/intake/evaluate", json={"full_name": "اسم آخر تماماً", "subject": "موضوع جديد",
                                                              "national_id": NID}, headers=HEADERS)
    assert by_id.json()["person"]["per_id"] == reply.json()["per_id"]


def test_the_keyed_hash_matches_but_a_bare_sha256_computed_outside_does_not(keyed_client):
    keyed_client.post("/yahya/cases", json={"full_name": "فلان الفلاني", "subject": "موضوع", "national_id": NID},
                      headers=HEADERS)

    def person_for(nid_hash):
        return keyed_client.post("/yahya/intake/evaluate", json={"full_name": "اسم آخر تماماً", "subject": "موضوع جديد",
                                                                 "national_id_hash": nid_hash}, headers=HEADERS).json()["person"]

    assert person_for(KEYED) is not None
    assert person_for(BARE) is None


def test_an_intake_draft_keeps_and_returns_only_the_keyed_hash(keyed_settings):
    intake = IntakeDraftExtraction(domain="COR", full_name="مشاعل الحارثي", national_id=NID, subject="خطاب إحالة",
                                   confidence=0.97)
    app = create_app(keyed_settings, extractor=FakeExtractor(drafts=[], intake_draft=intake))
    with TestClient(app) as client:
        letter = _non_tabular_docx_bytes("خطاب إحالة للموظفة مشاعل الحارثي")
        document_id = client.post("/documents/upload", params={"auto_intake": True},
                                  files={"file": ("letter.docx", letter)}, headers=HEADERS).json()["document_id"]
        body = client.get(f"/documents/{document_id}/intake-draft", headers=HEADERS).json()
        assert body["national_id_hash"] == KEYED and BARE not in str(body)


# ---------------------------------------------------------------------- moving a database to the key
def _bare_database(path: Path) -> None:
    database = open_db(path)
    with database.session() as session:
        session.add(PersonRecord(per_id="PER-0001", full_name="فلان", national_id_hash=BARE))
        session.add(PersonRecord(per_id="PER-0002", full_name="علان"))
        document = Document(filename="a.docx", file_type="docx", file_size=1, stored_path="a", status="completed")
        session.add(document)
        session.flush()
        session.add(DocumentIntakeDraft(document_id=document.id, domain="COR", national_id_hash=BARE))
        session.commit()
    database.dispose()


def _hashes(path: Path) -> tuple:
    db = sqlite3.connect(path)
    try:
        people = db.execute("SELECT per_id, national_id_hash FROM person_records ORDER BY per_id").fetchall()
        drafts = db.execute("SELECT national_id_hash FROM document_intake_drafts").fetchall()
        return people, drafts
    finally:
        db.close()


def test_the_first_start_with_a_key_moves_every_stored_hash_once(tmp_path):
    path = tmp_path / "app.db"
    _bare_database(path)

    for _ in range(2):          # the second start must not wrap the hashes again
        open_db(path, KEY).dispose()

    assert _hashes(path) == ([("PER-0001", KEYED), ("PER-0002", None)], [(KEYED,)])
    assert BARE.encode() not in path.read_bytes()       # vacuumed: the bare hash is not left in a free page


def test_after_the_move_the_old_person_is_found_by_the_id(tmp_path):
    path = tmp_path / "app.db"
    _bare_database(path)
    database = open_db(path, KEY)
    with database.session() as session:
        meta = session.get(AppMeta, "national_id_hash_scheme")
        assert meta is not None and meta.value.startswith("hmac-sha256:") and KEY not in meta.value
    database.dispose()

    settings = Settings(api_key=API_KEY, storage_dir=tmp_path, database_url=f"sqlite:///{path}",
                        national_id_hash_key=KEY)
    with TestClient(create_app(settings, extractor=FakeExtractor(drafts=[]))) as client:
        found = client.post("/yahya/intake/evaluate", json={"full_name": "اسم آخر تماماً", "subject": "موضوع",
                                                            "national_id": NID}, headers=HEADERS).json()["person"]
        assert found["per_id"] == "PER-0001"


def test_a_keyed_database_refuses_to_start_without_its_key_or_with_another(tmp_path):
    path = tmp_path / "app.db"
    open_db(path, KEY).dispose()

    with pytest.raises(NationalIdKeyMismatch, match="set NATIONAL_ID_HASH_KEY"):
        open_db(path)
    with pytest.raises(NationalIdKeyMismatch, match="not the key"):
        open_db(path, OTHER_KEY)
    open_db(path, KEY).dispose()        # the right key still works


def test_a_database_without_a_key_stays_bare_and_writes_no_mark(tmp_path):
    path = tmp_path / "app.db"
    _bare_database(path)
    open_db(path).dispose()
    assert _hashes(path)[0][0] == ("PER-0001", BARE)
    db = sqlite3.connect(path)
    assert db.execute("SELECT COUNT(*) FROM app_meta").fetchone() == (0,)
    db.close()


def test_a_plain_id_left_by_an_old_version_is_hashed_with_the_key(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(f"""
        CREATE TABLE document_intake_drafts (id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER NOT NULL,
            domain TEXT NOT NULL, national_id TEXT, auto_intake BOOLEAN NOT NULL, evaluation_json TEXT,
            created_at DATETIME NOT NULL);
        INSERT INTO document_intake_drafts (document_id, domain, national_id, auto_intake, created_at)
            VALUES (1, 'COR', '{NID}', 0, '2026-01-01 00:00:00');
    """)
    old.commit()
    old.close()

    for _ in range(2):
        open_db(path, KEY).dispose()

    check = sqlite3.connect(path)
    assert check.execute("SELECT national_id, national_id_hash FROM document_intake_drafts").fetchall() == [(None, KEYED)]
    check.close()
    raw = path.read_bytes()
    assert NID.encode() not in raw and BARE.encode() not in raw


# ---------------------------------------------------------------------- deployment
def test_only_the_backend_receives_the_key_in_docker_compose():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert compose.count('NATIONAL_ID_HASH_KEY: ""') == 2       # frontend and n8n blank what env_file gave them
    assert "NATIONAL_ID_HASH_KEY=" in (ROOT / ".env.example").read_text(encoding="utf-8")
