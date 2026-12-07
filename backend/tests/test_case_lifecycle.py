"""Closing a case (`POST /yahya/cases/{id}/close`), the closed-case index it feeds, and the legacy-correction backfill."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from database.models import CaseEvent, CaseRecord
from feedback_loop.chroma_db import CorrectionStore
from services.policy_gate import POLICY_VERSION
from tests.conftest import HEADERS, TrigramEmbedding
from tests.test_drafts import make_client, new_case, precedents  # noqa: F401  (fixture)


@pytest.fixture
def client(settings, precedents):  # noqa: F811
    with make_client(settings, precedents) as client:
        yield client


def close(client, case_id, reason="صُرفت المستحقات بأثر رجعي", **extra):
    return client.post(f"/yahya/cases/{case_id}/close", json={"reason": reason, **extra}, headers=HEADERS)


def events(client, case_id) -> list[CaseEvent]:
    with client.app.state.db.session() as session:
        return list(session.scalars(select(CaseEvent).where(CaseEvent.case_id == case_id).order_by(CaseEvent.id)))


def test_closing_sets_the_status_and_the_reason(client):
    case_id = new_case(client, "صرف بدل سكن متأخر")
    reply = close(client, case_id)
    assert reply.status_code == 200
    assert reply.json()["status"] == "CLS" and reply.json()["close_reason"] == "صُرفت المستحقات بأثر رجعي"


def test_closing_appends_a_stamped_event_and_never_rewrites_history(client):
    case_id = new_case(client, "صرف بدل سكن متأخر")
    close(client, case_id, actor="human")
    first, last = events(client, case_id)
    assert first.ev_id == "EV-001" and first.new_value == "NEW"
    assert (last.ev_id, last.event_type, last.old_value, last.new_value, last.actor, last.policy_version) == \
        ("EV-002", "STATUS_CHANGE", "NEW", "CLS", "human", POLICY_VERSION)
    assert last.reason == "صُرفت المستحقات بأثر رجعي"


def test_the_event_records_the_status_the_case_had(client):
    case_id = new_case(client, "صرف بدل سكن متأخر")
    client.post("/yahya/cases/" + case_id + "/events", json={"description": "x"}, headers=HEADERS)
    with client.app.state.db.session() as session:
        session.get(CaseRecord, case_id).status = "WAI"
        session.commit()
    close(client, case_id)
    assert events(client, case_id)[-1].old_value == "WAI"


def test_a_closed_case_cannot_be_closed_again(client):
    case_id = new_case(client, "صرف بدل سكن متأخر")
    close(client, case_id)
    assert close(client, case_id).status_code == 409
    assert len(events(client, case_id)) == 2


def test_an_unknown_case_is_404_and_an_empty_reason_is_refused(client):
    assert close(client, "PAY-2000-999").status_code == 404
    case_id = new_case(client, "صرف بدل سكن متأخر")
    assert close(client, case_id, reason="").status_code == 422
    assert close(client, case_id, actor="robot").status_code == 422
    assert client.get(f"/yahya/cases/{case_id}", headers=HEADERS).json()["status"] == "NEW"


def test_closing_requires_the_api_key(client):
    case_id = new_case(client, "صرف بدل سكن متأخر")
    assert client.post(f"/yahya/cases/{case_id}/close", json={"reason": "x"}).status_code in (401, 403)


def test_a_closed_case_enters_the_precedent_index_at_once(client, precedents):  # noqa: F811
    case_id = new_case(client, "صرف بدل سكن متأخر")
    assert precedents.count() == 0
    close(client, case_id)
    found = precedents.search("صرف بدل سكن متأخر", "PAY", 3)
    assert [p.case_id for p in found] == [case_id]
    assert "صُرفت المستحقات" in found[0].resolution


def test_a_failing_index_does_not_undo_the_close(client, precedents, monkeypatch):  # noqa: F811
    monkeypatch.setattr(type(precedents), "indexed", lambda self: (_ for _ in ()).throw(RuntimeError("down")))
    case_id = new_case(client, "صرف بدل سكن متأخر")
    assert close(client, case_id).status_code == 200
    assert client.get(f"/yahya/cases/{case_id}", headers=HEADERS).json()["status"] == "CLS"


def test_a_waiting_case_can_be_opened_by_the_create_endpoint_only_as_new_or_wai(client):
    body = {"full_name": "موظف", "subject": "تصحيح", "domain": "PAY"}
    assert client.post("/yahya/cases", json={**body, "status": "WAI"}, headers=HEADERS).json()["status"] == "WAI"
    assert client.post("/yahya/cases", json={**body, "status": "CLS"}, headers=HEADERS).status_code == 422


# ---------------------------------------------------------------------- backfill of corrections without a domain
def test_old_corrections_without_a_domain_become_pay_and_are_offered_again(settings):
    store = CorrectionStore(settings.chroma_dir, TrigramEmbedding())
    store.upsert("old", "employee_name", "Ahmed Ali", "Old Fix", verified=True)
    store.upsert("leg", "employee_name", "Ahmed Ali", "Leg Fix", verified=True, domain="LEG")
    assert store.everything("PAY") == []

    assert store.backfill_domain() == 1
    assert [n.vector_id for n in store.everything("PAY")] == ["old"]
    assert [n.vector_id for n in store.everything("LEG")] == ["leg"]            # a domain already set is never changed
    assert store.collection.get(ids=["old"], include=["metadatas"])["metadatas"][0]["corrected_value"] == "Old Fix"
    assert store.backfill_domain() == 0                                          # idempotent


def test_the_backfill_keeps_unverified_corrections_unverified(settings):
    store = CorrectionStore(settings.chroma_dir, TrigramEmbedding())
    store.upsert("unv", "employee_name", "Ahmed Ali", "Fix", verified=False)
    store.backfill_domain()
    assert store.everything("PAY") == []
