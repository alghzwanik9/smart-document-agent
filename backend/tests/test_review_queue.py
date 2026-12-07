"""The human-review queue (`GET /yahya/review-queue`): documents the policy gate sent to a person that no person has acted on."""
from __future__ import annotations

import pytest

from services.policy_gate import POLICY_VERSION
from tests.conftest import HEADERS
from tests.test_drafts import make_client, new_case, precedents  # noqa: F401  (fixture)
from tests.test_review_ui import upload_letter


@pytest.fixture
def client(settings, precedents):  # noqa: F811
    with make_client(settings, precedents) as client:
        yield client


def queue(client, **params) -> list[dict]:
    reply = client.get("/yahya/review-queue", params=params, headers=HEADERS)
    assert reply.status_code == 200
    return reply.json()


def human_case(client, document_id: int, **extra) -> dict:
    body = {"full_name": "فهد العتيبي", "subject": "تظلم", "domain": "LEG", "document_id": document_id,
            "actor": "human", "policy_version": POLICY_VERSION, **extra}
    reply = client.post("/yahya/cases", json=body, headers=HEADERS)
    assert reply.status_code == 201
    return reply.json()


def test_an_empty_registry_has_an_empty_queue(client):
    assert queue(client) == []


def test_a_yellow_path_document_is_queued_with_its_reasons(client):
    document_id = upload_letter(client)                                    # LEG: always reviewed
    [item] = queue(client)
    assert item["document_id"] == document_id and item["domain"] == "LEG"
    assert item["subject"] == "تظلم إداري من قرار نقل" and item["full_name"] == "فهد العتيبي"
    assert item["policy_version"] == POLICY_VERSION and item["reasons"]
    assert item["recommended_action"] in {"link_existing", "open_new_case", "request_correction"}


def test_a_green_path_document_is_not_queued(client):
    upload_letter(client, domain="COR", subject="إفادة بتسلّم مستند")
    assert queue(client) == []


def test_the_queue_never_carries_a_national_id_or_the_document_text(client):
    upload_letter(client)
    [item] = queue(client)
    assert "national_id" not in item and "evaluation" not in item and "text" not in item


def test_the_oldest_document_comes_first(client):
    first = upload_letter(client, subject="تظلم أول", name="موظف أول")
    second = upload_letter(client, subject="تظلم ثان", name="موظف ثان")
    assert [i["document_id"] for i in queue(client)] == [first, second]


def test_a_case_opened_by_a_person_from_the_document_takes_it_out(client):
    kept, handled = upload_letter(client, subject="تظلم أول"), upload_letter(client, subject="تظلم ثان")
    human_case(client, handled)
    assert [i["document_id"] for i in queue(client)] == [kept]


def test_a_review_event_by_a_person_takes_the_document_out(client):
    document_id = upload_letter(client)
    case_id = new_case(client, "قضية قائمة")
    client.post(f"/yahya/cases/{case_id}/events", headers=HEADERS, json={
        "event_type": "REVIEW_LINK", "description": "ربط", "actor": "human", "document_id": document_id,
        "policy_version": POLICY_VERSION})
    assert queue(client) == []


def test_an_event_by_the_system_does_not_take_the_document_out(client):
    document_id = upload_letter(client)
    case_id = new_case(client, "قضية قائمة")
    client.post(f"/yahya/cases/{case_id}/events", headers=HEADERS, json={
        "description": "إشعار آلي", "actor": "system", "document_id": document_id})
    assert [i["document_id"] for i in queue(client)] == [document_id]


def test_a_correction_request_that_opens_a_waiting_case_takes_the_document_out(client):
    document_id = upload_letter(client)
    human_case(client, document_id, status="WAI")
    assert queue(client) == []


def test_the_limit_caps_the_list(client):
    for n in range(3):
        upload_letter(client, subject=f"تظلم رقم {n}", name=f"موظف {n}")
    assert len(queue(client)) == 3 and len(queue(client, limit=2)) == 2
    assert client.get("/yahya/review-queue", params={"limit": 0}, headers=HEADERS).status_code == 422


def test_the_queue_requires_the_api_key(client):
    assert client.get("/yahya/review-queue").status_code in (401, 403)
