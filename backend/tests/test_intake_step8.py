"""Step 8: a duplicate upload completes the intake decision the first one did not make, and a national ID is never kept
or returned as plain text by an intake draft (only its sha256)."""
from __future__ import annotations

import hashlib
import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from core.schemas import FieldDraft, IntakeDraftExtraction
from database.connection import Database
from database.models import CaseRecord, Document, DocumentIntakeDraft, PersonRecord
from main import create_app
from tests import samples
from tests.conftest import HEADERS, FakeExtractor
from tests.test_corrections_api import correct
from tests.test_documents_api import _non_tabular_docx_bytes, upload

NID = "1098765432"
NID_HASH = hashlib.sha256(NID.encode()).hexdigest()


def upload_auto(client, name, data):
    return client.post("/documents/upload", params={"auto_intake": True}, files={"file": (name, data)}, headers=HEADERS)


def rows_of(client, document_id) -> list[dict]:
    return client.get(f"/documents/{document_id}/extracted_fields", headers=HEADERS).json()


def draft_of(client, document_id):
    return client.get(f"/documents/{document_id}/intake-draft", headers=HEADERS)


def stored_draft(client, document_id) -> DocumentIntakeDraft | None:
    with client.app.state.db.session() as session:
        return session.scalar(select(DocumentIntakeDraft).where(DocumentIntakeDraft.document_id == document_id))


def letter_app(settings, **overrides):
    intake = IntakeDraftExtraction(domain="COR", full_name="مشاعل الحارثي", national_id=NID, subject="خطاب إحالة",
                                   confidence=0.97, **overrides)
    return create_app(settings, extractor=FakeExtractor(drafts=[], intake_draft=intake))


LETTER = _non_tabular_docx_bytes("خطاب إحالة للموظفة مشاعل الحارثي")


# ---------------------------------------------------------------------- a duplicate completes the decision
def test_a_payroll_sheet_uploaded_without_auto_intake_gets_its_decision_from_a_duplicate_upload(client):
    first = upload(client, "a.csv", samples.csv_bytes()).json()
    assert draft_of(client, first["document_id"]).status_code == 404
    rows_before = rows_of(client, first["document_id"])

    again = upload_auto(client, "a.csv", samples.csv_bytes())
    assert again.status_code == 200 and again.json() == {**first, "duplicate": True, "status": "completed"}

    draft = draft_of(client, first["document_id"]).json()
    assert draft["auto_intake"] is True and draft["evaluation"]["decision"] == "NO_MATCH"
    assert draft["policy"]["path"] in ("auto_register", "human_review")
    assert rows_of(client, first["document_id"]) == rows_before       # not a field added, changed or repeated


def test_the_rebuilt_payroll_draft_uses_the_corrected_values_and_keeps_the_corrections(client):
    document_id = upload(client, "a.csv", samples.csv_bytes()).json()["document_id"]
    name_field = next(f for f in rows_of(client, document_id) if f["field_name"] == "employee_name"
                      and f["record_index"] == 0)
    assert correct(client, document_id, name_field["id"], "Corrected Name").status_code == 200

    upload_auto(client, "a.csv", samples.csv_bytes())

    assert draft_of(client, document_id).json()["full_name"] == "Corrected Name"
    after = next(f for f in rows_of(client, document_id) if f["id"] == name_field["id"])
    assert after["is_corrected"] is True and after["corrected_value"] == "Corrected Name"


def test_a_non_tabular_draft_is_only_evaluated_and_the_model_is_not_asked_again(settings):
    extractor = FakeExtractor(drafts=[], intake_draft=IntakeDraftExtraction(domain="COR", full_name="مشاعل", subject="خطاب",
                                                                           confidence=0.97))
    asked: list[str] = []
    real = extractor.extract_intake_draft
    extractor.extract_intake_draft = lambda text: asked.append(text) or real(text)
    with TestClient(create_app(settings, extractor=extractor)) as client:
        document_id = upload(client, "l.docx", LETTER).json()["document_id"]
        before = draft_of(client, document_id).json()
        assert before["evaluation"] is None and before["policy"] is None
        assert len(asked) == 1

        assert upload_auto(client, "l.docx", LETTER).json()["duplicate"] is True

        after = draft_of(client, document_id).json()
        assert after["auto_intake"] is True and after["evaluation"]["decision"] == "NO_MATCH"
        assert after["policy"]["path"] == "auto_register"
        assert len(asked) == 1                              # the model was not asked a second time
        with client.app.state.db.session() as session:      # and nothing was registered
            assert session.scalar(select(func.count()).select_from(CaseRecord)) == 0


def test_a_duplicate_does_not_touch_a_document_that_already_has_its_decision(client):
    document_id = upload_auto(client, "a.csv", samples.csv_bytes()).json()["document_id"]
    first = stored_draft(client, document_id)
    upload_auto(client, "a.csv", samples.csv_bytes())
    again = stored_draft(client, document_id)
    assert (again.id, again.created_at, again.policy_json, again.evaluation_json) \
        == (first.id, first.created_at, first.policy_json, first.evaluation_json)


def test_a_duplicate_without_auto_intake_changes_nothing(client):
    document_id = upload(client, "a.csv", samples.csv_bytes()).json()["document_id"]
    assert upload(client, "a.csv", samples.csv_bytes()).json()["duplicate"] is True
    assert draft_of(client, document_id).status_code == 404


def test_a_document_still_being_processed_is_not_completed_by_a_duplicate(client):
    document_id = upload(client, "a.csv", samples.csv_bytes()).json()["document_id"]
    with client.app.state.db.session() as session:
        session.get(Document, document_id).status = "processing"
        session.commit()
    again = upload_auto(client, "a.csv", samples.csv_bytes()).json()
    assert again["duplicate"] is True and again["status"] == "processing"
    assert draft_of(client, document_id).status_code == 404


def test_the_same_policy_decision_comes_from_a_first_upload_and_from_a_duplicate(client):
    direct = upload_auto(client, "a.csv", samples.csv_bytes()).json()["document_id"]
    later = upload(client, "b.csv", samples.csv_bytes(samples.variant_rows(1))).json()["document_id"]
    upload_auto(client, "b.csv", samples.csv_bytes(samples.variant_rows(1)))
    assert draft_of(client, later).json()["policy"] == draft_of(client, direct).json()["policy"]


# ---------------------------------------------------------------------- a national ID is never stored or returned
def test_the_draft_returns_the_hash_of_the_national_id_and_never_the_id(settings):
    with TestClient(letter_app(settings)) as client:
        document_id = upload_auto(client, "l.docx", LETTER).json()["document_id"]
        reply = draft_of(client, document_id)
    assert reply.status_code == 200
    body = reply.json()
    assert body["national_id_hash"] == NID_HASH and "national_id" not in body
    assert NID not in reply.text


def test_the_id_is_in_no_column_of_the_database_nor_in_its_file(settings):
    with TestClient(letter_app(settings)) as client:
        upload_auto(client, "l.docx", LETTER)
        row = stored_draft(client, 1)
        assert row.national_id_hash == NID_HASH and not hasattr(row, "national_id")
    raw = sqlite3.connect(str(settings.storage_dir / "app.db"))
    try:
        dump = "\n".join(raw.iterdump())
    finally:
        raw.close()
    assert NID not in dump and NID_HASH in dump


def test_the_hash_in_the_draft_matches_an_existing_person_by_id(settings):
    with TestClient(letter_app(settings)) as client:
        with client.app.state.db.session() as session:
            session.add(PersonRecord(per_id="PER-0001", full_name="اسم مختلف تماماً", national_id_hash=NID_HASH))
            session.add(CaseRecord(case_id="COR-2026-0001", per_id="PER-0001", subject="موضوع سابق", domain="COR",
                                   status="ANL"))
            session.commit()
        document_id = upload_auto(client, "l.docx", LETTER).json()["document_id"]
        evaluation = draft_of(client, document_id).json()["evaluation"]
    assert evaluation["person"]["per_id"] == "PER-0001"
    assert evaluation["decision"] == "SAME_PERSON_NEW_TOPIC"


def test_evaluate_and_create_case_take_the_hash_in_place_of_the_id(client):
    body = {"full_name": "فلان الفلاني", "subject": "موضوع", "national_id_hash": NID_HASH}
    case = client.post("/yahya/cases", json=body, headers=HEADERS)
    assert case.status_code == 201
    with client.app.state.db.session() as session:
        assert session.scalar(select(PersonRecord.national_id_hash)) == NID_HASH

    found = client.post("/yahya/intake/evaluate", json={**body, "full_name": "اسم آخر", "subject": "غيره"},
                        headers=HEADERS).json()
    assert found["person"] is not None and found["person"]["per_id"] == case.json()["per_id"]


def test_the_id_wins_over_a_hash_sent_with_it(client):
    other = hashlib.sha256(b"2000000000").hexdigest()
    client.post("/yahya/cases", json={"full_name": "فلان", "subject": "موضوع", "national_id": NID,
                                      "national_id_hash": other}, headers=HEADERS)
    with client.app.state.db.session() as session:
        assert session.scalar(select(PersonRecord.national_id_hash)) == NID_HASH


@pytest.mark.parametrize("bad", ["abc", NID, NID_HASH.upper(), NID_HASH[:-1]])
def test_a_value_that_is_not_a_sha256_is_refused(client, bad):
    reply = client.post("/yahya/intake/evaluate", json={"full_name": "x", "subject": "y", "national_id_hash": bad},
                        headers=HEADERS)
    assert reply.status_code == 422


# ---------------------------------------------------------------------- upgrading a database that holds plain IDs
def test_an_old_database_loses_its_plain_ids_once_and_keeps_them_as_hashes(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(f"""
        CREATE TABLE document_intake_drafts (id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER NOT NULL,
            domain TEXT NOT NULL, national_id TEXT, auto_intake BOOLEAN NOT NULL, evaluation_json TEXT,
            created_at DATETIME NOT NULL);
        INSERT INTO document_intake_drafts (document_id, domain, national_id, auto_intake, created_at)
            VALUES (1, 'COR', '{NID}', 0, '2026-01-01 00:00:00'), (2, 'COR', NULL, 0, '2026-01-01 00:00:00');
    """)
    old.commit()
    old.close()

    for _ in range(2):
        database = Database(f"sqlite:///{path}")
        database.create_tables()
        database.dispose()

    check = sqlite3.connect(path)
    rows = check.execute("SELECT document_id, national_id, national_id_hash FROM document_intake_drafts ORDER BY id").fetchall()
    assert rows == [(1, None, NID_HASH), (2, None, None)]
    check.close()
    assert NID.encode() not in path.read_bytes()        # vacuumed: the old page is gone too
