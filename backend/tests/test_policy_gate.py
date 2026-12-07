"""Step 1: the policy gate, SHA-256 deduplication of uploads, and the policy version stamped on every case event."""
from __future__ import annotations

import hashlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

from core.schemas import FieldDraft, IntakeDraftExtraction, IntakeEvaluationResult
from database.connection import Database
from main import create_app
from services.policy_gate import POLICY_VERSION, evaluate_policy_gate
from tests import samples
from tests.conftest import HEADERS, FakeExtractor
from tests.test_corrections_api import correct, fields_of
from tests.test_documents_api import _non_tabular_docx_bytes, upload


# ---------------------------------------------------------------------- the gate itself (pure)
def evaluation(decision="NO_MATCH", priority="P2") -> IntakeEvaluationResult:
    return IntakeEvaluationResult(decision=decision, suggested_priority=priority, reason="test")


def gate(decision="NO_MATCH", priority="P2", confidence=0.95, warnings=(), domain="PAY", amount=1000.0, **extra):
    return evaluate_policy_gate(evaluation(decision, priority), confidence, list(warnings), domain, amount, **extra)


def test_the_version_of_the_policy_is_1_1_0():
    assert POLICY_VERSION == "1.1.0"
    assert gate().policy_version == "1.1.0"


@pytest.mark.parametrize("domain", ["PAY", "COR"])
def test_a_clean_new_intake_in_an_automatic_domain_is_registered_by_itself(domain):
    decision = gate(domain=domain)
    assert decision.path == "auto_register"
    assert decision.recommended_action == "auto_commit"
    assert decision.reasons == []


@pytest.mark.parametrize("confidence", [0.90, 0.92, 1.0])
def test_a_confidence_of_point_ninety_or_more_stays_on_the_green_path(confidence):
    assert gate(confidence=confidence).path == "auto_register"


def test_a_page_re_read_by_the_vision_model_is_reviewed_whatever_the_confidence():
    decision = gate(confidence=0.99, vlm_reread=True)
    assert decision.path == "human_review" and decision.reasons == ["ocr:vlm_reread"]
    assert decision.recommended_action == "request_correction"


@pytest.mark.parametrize("amount", [0.0, 49999.99, 50000.0, None])
def test_an_amount_up_to_the_limit_stays_on_the_green_path(amount):
    assert gate(amount=amount).path == "auto_register"


@pytest.mark.parametrize("overrides, reason", [
    ({"amount": 50000.01}, "amount:over_limit"),
    ({"domain": "LEG"}, "domain:LEG"),
    ({"domain": "AUD"}, "domain:AUD"),
    ({"priority": "P1"}, "priority:P1"),
    ({"decision": "SIMILAR_FOUND"}, "decision:SIMILAR_FOUND"),
    ({"decision": "SAME_PERSON_NEW_TOPIC"}, "decision:SAME_PERSON_NEW_TOPIC"),
    ({"warnings": ["w"]}, "payroll_warnings:1"),
    ({"warnings": ["w", "x"]}, "payroll_warnings:2"),
    ({"confidence": 0.899}, "confidence:below_threshold"),
    ({"confidence": None}, "confidence:below_threshold"),
    ({"domain": "XYZ"}, "domain:unsupported:XYZ"),
])
def test_every_yellow_path_trigger_sends_the_intake_to_a_person(overrides, reason):
    decision = gate(**overrides)
    assert decision.path == "human_review"
    assert reason in decision.reasons


def test_a_green_intake_with_p1_priority_is_still_reviewed():
    decision = gate(priority="P1")
    assert decision.path == "human_review" and decision.reasons == ["priority:P1"]


def test_every_failing_condition_is_listed_in_a_stable_order():
    decision = gate(decision="SIMILAR_FOUND", priority="P1", domain="LEG", warnings=["w"], amount=60000.0,
                    confidence=0.5)
    assert decision.reasons == ["decision:SIMILAR_FOUND", "priority:P1", "domain:LEG", "payroll_warnings:1",
                                "amount:over_limit", "confidence:below_threshold"]


@pytest.mark.parametrize("overrides, action", [
    ({"decision": "SIMILAR_FOUND"}, "link_existing"),
    ({"decision": "SAME_PERSON_NEW_TOPIC"}, "open_new_case"),
    ({"domain": "LEG"}, "open_new_case"),
    ({"priority": "P1"}, "open_new_case"),
    ({"amount": 90000.0}, "open_new_case"),
    ({"warnings": ["w"]}, "request_correction"),
    ({"confidence": 0.5}, "request_correction"),
    ({"vlm_reread": True}, "request_correction"),
    ({"decision": "SIMILAR_FOUND", "warnings": ["w"]}, "request_correction"),   # doubtful data comes first
])
def test_the_recommended_action_follows_the_reason(overrides, action):
    assert gate(**overrides).recommended_action == action


# ---------------------------------------------------------------------- duplicate uploads
def test_the_same_bytes_uploaded_twice_link_to_the_first_document(client, settings):
    data = samples.csv_bytes()
    first = upload(client, "a.csv", data)
    second = upload(client, "renamed.csv", data)

    assert first.status_code == 202 and first.json()["duplicate"] is False
    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["document_id"] == first.json()["document_id"]
    assert len(list(settings.storage_dir.glob("*.csv"))) == 1       # the second copy was never stored
    assert client.get("/documents", headers=HEADERS).json()["total"] == 1


def test_the_hash_of_the_bytes_is_kept_with_the_document(client):
    data = samples.csv_bytes()
    document_id = upload(client, "a.csv", data).json()["document_id"]
    body = client.get(f"/documents/{document_id}", headers=HEADERS).json()
    assert body["file_sha256"] == hashlib.sha256(data).hexdigest()


def test_different_bytes_are_different_documents(client):
    first = upload(client, "a.csv", samples.csv_bytes()).json()
    second = upload(client, "b.csv", samples.csv_bytes(samples.variant_rows(1))).json()
    assert second["duplicate"] is False and second["document_id"] != first["document_id"]


def test_a_failed_document_does_not_block_uploading_the_same_bytes_again(client, extractor):
    from document_processing import ProcessingError

    extractor.error = ProcessingError("provider down")
    first = upload(client, "a.csv", samples.csv_bytes()).json()
    extractor.error = None
    second = upload(client, "a.csv", samples.csv_bytes())
    assert second.status_code == 202 and second.json()["duplicate"] is False
    assert second.json()["document_id"] != first["document_id"]


def test_a_refused_file_is_never_hashed_into_a_duplicate(client):
    assert upload(client, "a.csv", b"").status_code == 400
    assert upload(client, "a.csv", b"").status_code == 400


# ---------------------------------------------------------------------- the decision on an automatic intake
def _auto_upload(client, name="p.csv", data=None):
    return client.post("/documents/upload", params={"auto_intake": True},
                       files={"file": (name, data or samples.csv_bytes())}, headers=HEADERS).json()["document_id"]


def _policy(client, document_id) -> dict | None:
    return client.get(f"/documents/{document_id}/intake-draft", headers=HEADERS).json()["policy"]


def _payroll_drafts(confidence=0.97, second_id="E002"):
    return [
        FieldDraft(record_index=0, field_name="employee_name", value="Ahmed Ali", confidence=confidence),
        FieldDraft(record_index=0, field_name="employee_id", value="E001", confidence=confidence),
        FieldDraft(record_index=0, field_name="net_salary", value="5300", confidence=confidence),
        FieldDraft(record_index=1, field_name="employee_name", value="Sara Omar", confidence=confidence),
        FieldDraft(record_index=1, field_name="employee_id", value=second_id, confidence=confidence),
        FieldDraft(record_index=1, field_name="net_salary", value="5700", confidence=confidence),
    ]


def test_a_clean_confident_payroll_sheet_is_decided_green(settings):
    with TestClient(create_app(settings, extractor=FakeExtractor(drafts=_payroll_drafts()))) as client:
        policy = _policy(client, _auto_upload(client))
    assert policy["path"] == "auto_register" and policy["policy_version"] == "1.1.0"
    assert policy["recommended_action"] == "auto_commit" and policy["reasons"] == []


def test_a_payroll_sheet_of_grounded_values_at_point_nine_is_green(settings):
    """Names and ids read from the sheet score 0.9 (GROUNDED_CONFIDENCE): that is enough since policy 1.1.0."""
    with TestClient(create_app(settings, extractor=FakeExtractor(drafts=_payroll_drafts(confidence=0.9)))) as client:
        policy = _policy(client, _auto_upload(client))
    assert policy["path"] == "auto_register" and policy["reasons"] == []


def test_a_payroll_sheet_with_a_low_confidence_value_goes_to_a_person(settings):
    drafts = _payroll_drafts()
    drafts[2] = FieldDraft(record_index=0, field_name="net_salary", value="5300", confidence=0.6)
    with TestClient(create_app(settings, extractor=FakeExtractor(drafts=drafts))) as client:
        policy = _policy(client, _auto_upload(client))
    assert policy["path"] == "human_review"
    assert policy["reasons"] == ["confidence:below_threshold"]
    assert policy["recommended_action"] == "request_correction"


def test_payroll_quality_warnings_send_the_sheet_to_a_person(settings):
    drafts = _payroll_drafts(second_id="E001")        # the same employee id twice
    with TestClient(create_app(settings, extractor=FakeExtractor(drafts=drafts))) as client:
        policy = _policy(client, _auto_upload(client))
    assert policy["path"] == "human_review"
    assert any(reason.startswith("payroll_warnings:") for reason in policy["reasons"])
    assert policy["recommended_action"] == "request_correction"


def test_a_legal_letter_is_always_reviewed(settings):
    draft = IntakeDraftExtraction(domain="LEG", full_name="فهد العتيبي", subject="تظلم إداري", confidence=0.99)
    with TestClient(create_app(settings, extractor=FakeExtractor(drafts=[], intake_draft=draft))) as client:
        policy = _policy(client, _auto_upload(client, "memo.docx", _non_tabular_docx_bytes("تظلم إداري")))
    assert policy["path"] == "human_review" and "domain:LEG" in policy["reasons"]
    assert policy["recommended_action"] == "open_new_case"


def test_no_decision_is_made_without_auto_intake(settings):
    draft = IntakeDraftExtraction(domain="COR", full_name="مشاعل", subject="خطاب", confidence=0.99)
    with TestClient(create_app(settings, extractor=FakeExtractor(drafts=[], intake_draft=draft))) as client:
        document_id = upload(client, "l.docx", _non_tabular_docx_bytes("خطاب")).json()["document_id"]
        assert _policy(client, document_id) is None


# ---------------------------------------------------------------------- the policy version on case events
def _case(client, document_id=None, actor="agent") -> str:
    body = {"subject": "مطالبة بدل انتقال", "full_name": "Ahmed Ali", "document_id": document_id, "actor": actor}
    response = client.post("/yahya/cases", json=body, headers=HEADERS)
    assert response.status_code == 201
    return response.json()["case_id"]


def _events(client, case_id) -> list[dict]:
    return client.get(f"/yahya/cases/{case_id}", headers=HEADERS).json()["events"]


def test_the_first_event_of_a_case_carries_actor_document_and_policy_version(client):
    document_id = upload(client, "a.csv", samples.csv_bytes()).json()["document_id"]
    event = _events(client, _case(client, document_id))[0]
    assert (event["ev_id"], event["actor"]) == ("EV-001", "agent")
    assert event["policy_version"] == "1.1.0" and event["document_id"] == document_id


def test_an_added_event_is_stamped_with_the_current_policy_and_the_case_document(client):
    document_id = upload(client, "a.csv", samples.csv_bytes()).json()["document_id"]
    case_id = _case(client, document_id)
    added = client.post(f"/yahya/cases/{case_id}/events", json={"description": "ملاحظة", "actor": "human"},
                        headers=HEADERS)
    assert added.status_code == 201
    body = added.json()
    assert body["ev_id"] == "EV-002" and body["actor"] == "human"
    assert body["policy_version"] == "1.1.0" and body["document_id"] == document_id
    assert _events(client, case_id)[1]["policy_version"] == "1.1.0"        # persisted, not only echoed


def test_an_event_can_name_its_own_policy_version_and_document(client):
    first = upload(client, "a.csv", samples.csv_bytes()).json()["document_id"]
    other = upload(client, "b.csv", samples.csv_bytes(samples.variant_rows(2))).json()["document_id"]
    case_id = _case(client, first)
    body = client.post(f"/yahya/cases/{case_id}/events",
                       json={"description": "x", "policy_version": "0.9.0", "document_id": other},
                       headers=HEADERS).json()
    assert body["policy_version"] == "0.9.0" and body["document_id"] == other


def test_an_event_of_a_case_without_a_document_has_no_document(client):
    event = _events(client, _case(client))[0]
    assert event["document_id"] is None and event["policy_version"] == "1.1.0"


def test_correcting_a_field_of_a_linked_document_logs_a_stamped_human_event(client):
    document_id = upload(client, "a.xlsx", samples.xlsx_bytes()).json()["document_id"]
    case_id = _case(client, document_id)
    field = fields_of(client, document_id)["net_salary"]
    assert correct(client, document_id, field["id"], "5400").status_code == 200

    update = [e for e in _events(client, case_id) if e["event_type"] == "FIELD_UPDATE"]
    assert len(update) == 1
    assert update[0]["actor"] == "human" and update[0]["document_id"] == document_id
    assert update[0]["policy_version"] == "1.1.0"


def test_the_sync_export_carries_the_stamps(client):
    document_id = upload(client, "a.csv", samples.csv_bytes()).json()["document_id"]
    _case(client, document_id)
    exported = client.get("/yahya/sync-export", headers=HEADERS).json()
    event = exported["persons"][0]["cases"][0]["events"][0]
    assert event["policy_version"] == "1.1.0" and event["document_id"] == document_id


# ---------------------------------------------------------------------- upgrading an existing database
def test_an_old_database_gets_the_new_columns_once_and_keeps_its_rows(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE documents (id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT NOT NULL, file_type TEXT NOT NULL,
            file_size INTEGER NOT NULL, stored_path TEXT NOT NULL, upload_date DATETIME NOT NULL,
            status TEXT NOT NULL, error_message TEXT);
        CREATE TABLE case_events (id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL, ev_id TEXT NOT NULL,
            event_type TEXT NOT NULL, description TEXT NOT NULL, old_value TEXT, new_value TEXT, reason TEXT,
            actor TEXT NOT NULL DEFAULT 'human', confidence REAL, created_at DATETIME NOT NULL);
        CREATE TABLE document_intake_drafts (id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER NOT NULL,
            domain TEXT NOT NULL, auto_intake BOOLEAN NOT NULL, evaluation_json TEXT, created_at DATETIME NOT NULL);
        INSERT INTO case_events (case_id, ev_id, event_type, description, created_at)
            VALUES ('PAY-2026-0001', 'EV-001', 'INTAKE', 'old', '2026-01-01 00:00:00');
    """)
    old.commit()
    old.close()

    for _ in range(2):          # the second start must find nothing left to add
        database = Database(f"sqlite:///{path}")
        database.create_tables()
        database.dispose()

    check = sqlite3.connect(path)
    columns = lambda table: {row[1] for row in check.execute(f"PRAGMA table_info({table})")}
    assert "file_sha256" in columns("documents")
    assert {"policy_version", "document_id"} <= columns("case_events")
    assert "policy_json" in columns("document_intake_drafts")
    indexes = {row[1] for row in check.execute("PRAGMA index_list(documents)")}
    assert "ix_documents_file_sha256" in indexes
    assert check.execute("SELECT ev_id, policy_version FROM case_events").fetchall() == [("EV-001", None)]
    check.close()
