"""Step 5: the Streamlit human-review panel, driven headless (Streamlit's AppTest) against the real backend app.

The page runs as a user would use it: pick a document, evaluate it, generate the draft, edit it, approve. What lands in
SQLite is read back to check that only an approval writes, and that it writes as a human.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

from core.schemas import IntakeDraftExtraction
from database.models import CaseEvent, CaseRecord
from feedback_loop.case_precedents import PrecedentStore
from services.policy_gate import POLICY_VERSION
from tests.conftest import API_KEY, HEADERS, TrigramEmbedding
from tests.test_drafts import closed_case, make_client, new_case, registry
from tests.test_documents_api import _non_tabular_docx_bytes

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
VIEW = FRONTEND / "views" / "3_Yahya_Intake.py"
SUBJECT = "تظلم إداري من قرار نقل"
EVALUATE = "تقييم المعاملة والتحقق من السوابق"


@pytest.fixture
def precedents(settings) -> PrecedentStore:
    return PrecedentStore(settings.precedents_dir, TrigramEmbedding())


@pytest.fixture
def ui(settings, precedents, monkeypatch):
    """(backend client, function that opens the page). The page talks to the backend app in this process."""
    monkeypatch.syspath_prepend(str(FRONTEND))
    from utils.api_client import ApiClient

    with make_client(settings, precedents) as client:
        api = ApiClient("http://testserver", API_KEY, client=client)
        monkeypatch.setattr("utils.api_client.shared_client", lambda: api)
        yield client, lambda: AppTest.from_file(str(VIEW), default_timeout=60).run()


def upload_letter(client, domain="LEG", subject=SUBJECT, name="فهد العتيبي", national_id=None) -> int:
    draft = IntakeDraftExtraction(domain=domain, full_name=name, subject=subject, confidence=0.99, national_id=national_id)
    client.app.state.extractor.drafts, client.app.state.extractor.intake_draft = [], draft
    reply = client.post("/documents/upload", params={"auto_intake": True},
                        files={"file": (f"{subject}.docx", _non_tabular_docx_bytes(subject))}, headers=HEADERS)
    return reply.json()["document_id"]


def evaluated(open_page) -> AppTest:
    """The page with the first document chosen and evaluated."""
    page = open_page()
    page.checkbox[0].check().run()
    next(b for b in page.button if b.label == EVALUATE).click().run()
    assert not page.exception, page.exception
    return page


def texts(page: AppTest) -> str:
    return "\n".join(m.value for m in [*page.markdown, *page.caption, *page.info, *page.warning, *page.success, *page.error])


def press(page: AppTest, key: str) -> AppTest:
    page.button(key=key).click().run()
    assert not page.exception, page.exception
    return page


def events_of(client, case_id) -> list[CaseEvent]:
    with client.app.state.db.session() as session:
        return list(session.scalars(select(CaseEvent).where(CaseEvent.case_id == case_id).order_by(CaseEvent.id)))


# ---------------------------------------------------------------------- the panel appears for a Yellow Path document
def test_a_reviewed_document_shows_why_the_policy_version_and_no_draft_yet(ui):
    client, open_page = ui
    document_id = upload_letter(client)
    page = evaluated(open_page)
    body = texts(page)
    assert "مراجعة بشرية مطلوبة" in [s.value for s in page.subheader]
    assert "نطاق قانوني: يُراجَع دائماً" in body and f"نسخة السياسة: {POLICY_VERSION}" in body
    assert "ولّد المسودة أولاً" in body
    assert page.button(key=f"review-doc-{document_id}:generate").label == "توليد مسودة"
    assert not [b for b in page.button if ":approve:" in (b.key or "")]        # nothing can be approved before a draft


def test_a_green_document_gets_no_review_panel(ui):
    client, open_page = ui
    document_id = upload_letter(client, domain="COR", subject="إفادة بتسلّم مستند")
    policy = client.get(f"/documents/{document_id}/intake-draft", headers=HEADERS).json()["policy"]
    page = evaluated(open_page)
    assert policy["path"] == "auto_register" and "مراجعة بشرية مطلوبة" not in [s.value for s in page.subheader]


# ---------------------------------------------------------------------- the draft: shown, editable, never written
def test_generating_a_draft_shows_it_and_writes_nothing(ui):
    client, open_page = ui
    closed_case(client, SUBJECT, "حُفظ التظلم بعد التحقق", "LEG")
    document_id = upload_letter(client)
    before = registry(client)
    page = evaluated(open_page)
    press(page, f"review-doc-{document_id}:generate")
    body = texts(page)
    assert "ملخص المراجعة" in body and "الإجراء المقترح" in body and "LEG-" in body
    reply = page.text_area(key=f"review-doc-{document_id}:reply")
    assert reply.value.startswith("السلام عليكم") and "مسودة" in reply.value
    assert page.button(key=f"review-doc-{document_id}:generate").label == "تحديث المسودة"
    assert registry(client) == before


def test_the_reply_can_be_edited_and_a_refresh_brings_back_the_generated_text(ui):
    client, open_page = ui
    document_id = upload_letter(client)
    page = evaluated(open_page)
    press(page, f"review-doc-{document_id}:generate")
    generated = page.text_area(key=f"review-doc-{document_id}:reply").value
    page.text_area(key=f"review-doc-{document_id}:reply").set_value("نصي المعدّل").run()
    assert page.text_area(key=f"review-doc-{document_id}:reply").value == "نصي المعدّل"
    press(page, f"review-doc-{document_id}:generate")
    assert page.text_area(key=f"review-doc-{document_id}:reply").value == generated


# ---------------------------------------------------------------------- approval: a human act, appended, stamped
def test_approving_a_new_case_registers_it_as_a_human_with_the_policy_version(ui):
    client, open_page = ui
    document_id = upload_letter(client)
    page = evaluated(open_page)
    press(page, f"review-doc-{document_id}:generate")
    assert page.button(key=f"review-doc-{document_id}:approve:open_new_case").label == "اعتماد وقيد معاملة جديدة"
    press(page, f"review-doc-{document_id}:approve:open_new_case")
    assert "قُيِّدت المعاملة LEG-" in texts(page)
    cases = registry(client)["cases"]
    assert len(cases) == 1
    event = events_of(client, cases[0][0])[0]
    assert (event.ev_id, event.actor, event.policy_version, event.document_id) == ("EV-001", "human", POLICY_VERSION, document_id)
    assert event.description == "اعتماد بشري: قيد معاملة جديدة بعد المراجعة"
    assert not [b for b in page.button if ":approve:" in (b.key or "")]          # a second approval is not offered


def test_a_document_is_linked_to_an_existing_case_by_an_event_on_it(ui):
    client, open_page = ui
    existing = new_case(client, SUBJECT, "LEG")
    document_id = upload_letter(client, name="موظف تجريبي")
    page = evaluated(open_page)
    press(page, f"review-doc-{document_id}:generate")
    page.text_input(key=f"review-doc-{document_id}:note").set_value("متطابقة مع الدعوى القائمة").run()
    press(page, f"review-doc-{document_id}:approve:link_existing")
    events = events_of(client, existing)
    assert [e.ev_id for e in events] == ["EV-001", "EV-002"]
    link = events[-1]
    assert (link.event_type, link.actor, link.policy_version, link.document_id, link.new_value) == \
        ("REVIEW_LINK", "human", POLICY_VERSION, document_id, "link_existing")
    assert "ملاحظة: متطابقة مع الدعوى القائمة" in link.reason and "الإجراء المقترح" in link.reason
    assert len(registry(client)["cases"]) == 1                                     # nothing was opened
    assert f"EV-002 على المعاملة {existing}" in texts(page)


def test_requesting_a_correction_is_an_event_on_the_chosen_case(ui):
    client, open_page = ui
    existing = new_case(client, SUBJECT, "LEG")
    document_id = upload_letter(client, name="موظف تجريبي")
    page = evaluated(open_page)
    press(page, f"review-doc-{document_id}:generate")
    press(page, f"review-doc-{document_id}:approve:request_correction")
    event = events_of(client, existing)[-1]
    assert (event.event_type, event.actor, event.policy_version, event.new_value) == \
        ("REVIEW_CORRECTION", "human", POLICY_VERSION, "request_correction")


def test_without_an_existing_case_a_link_cannot_be_approved(ui):
    client, open_page = ui
    document_id = upload_letter(client)
    page = evaluated(open_page)
    press(page, f"review-doc-{document_id}:generate")
    assert page.button(key=f"review-doc-{document_id}:approve:link_existing").disabled
    assert not page.button(key=f"review-doc-{document_id}:approve:request_correction").disabled
    assert not page.button(key=f"review-doc-{document_id}:approve:open_new_case").disabled
    assert "لا توجد معاملة قائمة" in texts(page) and registry(client)["events"] == []


def test_without_an_existing_case_a_correction_request_opens_a_waiting_case(ui):
    client, open_page = ui
    document_id = upload_letter(client)
    page = evaluated(open_page)
    press(page, f"review-doc-{document_id}:generate")
    press(page, f"review-doc-{document_id}:approve:request_correction")
    cases = registry(client)["cases"]
    assert len(cases) == 1 and cases[0][1] == "WAI"
    event = events_of(client, cases[0][0])[0]
    assert (event.ev_id, event.event_type, event.actor, event.new_value, event.policy_version, event.document_id) == \
        ("EV-001", "INTAKE", "human", "WAI", POLICY_VERSION, document_id)
    assert "بانتظار الإفادة" in texts(page)


def test_the_manual_commit_form_is_hidden_while_the_review_panel_shows(ui):
    client, open_page = ui
    upload_letter(client)
    page = evaluated(open_page)
    assert "مراجعة بشرية مطلوبة" in [s.value for s in page.subheader]
    assert not [b for b in page.button if "Commit Case" in b.label]


def test_the_manual_commit_form_stays_for_a_green_document(ui):
    client, open_page = ui
    upload_letter(client, domain="COR", subject="إفادة بتسلّم مستند")
    page = evaluated(open_page)
    assert [b for b in page.button if "Commit Case" in b.label]


# ---------------------------------------------------------------------- closing a case from the hierarchy search
def searched(open_page, text) -> AppTest:
    page = open_page()
    page.text_input[-1].set_value(text).run()
    assert not page.exception, page.exception
    return page


def test_an_open_case_found_by_search_can_be_closed_with_a_reason(ui):
    client, open_page = ui
    case_id = new_case(client, "صرف بدل سكن متأخر")
    page = searched(open_page, "بدل سكن")
    page.text_input(key=f"close-reason-{case_id}").set_value("صُرف بأثر رجعي").run()
    press(page, f"close-{case_id}")

    with client.app.state.db.session() as session:
        case = session.get(CaseRecord, case_id)
        assert (case.status, case.close_reason) == ("CLS", "صُرف بأثر رجعي")
    event = events_of(client, case_id)[-1]
    assert (event.ev_id, event.event_type, event.actor, event.old_value, event.new_value, event.policy_version) ==         ("EV-002", "STATUS_CHANGE", "human", "NEW", "CLS", POLICY_VERSION)
    assert f"أُغلقت المعاملة {case_id} وسُجِّل الحدث EV-002" in texts(page)
    assert client.app.state.precedents.count() == 1                       # indexed as a precedent at once


def test_the_status_changes_in_the_page_at_once_and_the_close_form_goes(ui):
    client, open_page = ui
    case_id = new_case(client, "صرف بدل سكن متأخر")
    page = searched(open_page, "بدل سكن")
    assert any(case_id in e.label and "جديدة" in e.label for e in page.expander)
    page.text_input(key=f"close-reason-{case_id}").set_value("تم").run()
    press(page, f"close-{case_id}")
    assert any(case_id in e.label and "مغلقة" in e.label for e in page.expander)
    assert not [b for b in page.button if b.key == f"close-{case_id}"]    # no second close
    assert page.button(key=f"reopen-{case_id}").label == "إعادة فتح القضية"


def test_closing_needs_a_reason_and_writes_nothing_without_one(ui):
    client, open_page = ui
    case_id = new_case(client, "صرف بدل سكن متأخر")
    page = searched(open_page, "بدل سكن")
    press(page, f"close-{case_id}")
    assert "اكتب سبب الإغلاق" in texts(page)
    assert len(events_of(client, case_id)) == 1


def test_a_case_that_is_already_closed_shows_no_close_form(ui):
    client, open_page = ui
    case_id = new_case(client, "صرف بدل سكن متأخر")
    client.post(f"/yahya/cases/{case_id}/close", json={"reason": "تم"}, headers=HEADERS)
    page = searched(open_page, "بدل سكن")
    assert not [b for b in page.button if b.key == f"close-{case_id}"]


# ---------------------------------------------------------------------- reopening a closed case from the hierarchy search
def test_a_closed_case_found_by_search_can_be_reopened_with_a_reason(ui):
    client, open_page = ui
    case_id = new_case(client, "صرف بدل سكن متأخر")
    client.post(f"/yahya/cases/{case_id}/close", json={"reason": "تم"}, headers=HEADERS)
    assert client.app.state.precedents.count() == 1
    page = searched(open_page, "بدل سكن")
    page.text_input(key=f"reopen-reason-{case_id}").set_value("ظهرت مستندات جديدة").run()
    press(page, f"reopen-{case_id}")

    with client.app.state.db.session() as session:
        case = session.get(CaseRecord, case_id)
        assert (case.status, case.close_reason) == ("ANL", None)
    event = events_of(client, case_id)[-1]
    assert (event.ev_id, event.event_type, event.actor, event.old_value, event.new_value, event.reason, event.policy_version) == \
        ("EV-003", "STATUS_CHANGE", "human", "CLS", "ANL", "ظهرت مستندات جديدة", POLICY_VERSION)
    assert f"أُعيد فتح المعاملة {case_id} وسُجِّل الحدث EV-003" in texts(page)
    assert client.app.state.precedents.count() == 0                        # out of the precedent index at once


def test_after_reopening_the_status_shows_at_once_and_the_close_form_returns(ui):
    client, open_page = ui
    case_id = new_case(client, "صرف بدل سكن متأخر")
    client.post(f"/yahya/cases/{case_id}/close", json={"reason": "تم"}, headers=HEADERS)
    page = searched(open_page, "بدل سكن")
    page.text_input(key=f"reopen-reason-{case_id}").set_value("ظهرت مستندات").run()
    press(page, f"reopen-{case_id}")
    assert any(case_id in e.label and "قيد الدراسة" in e.label for e in page.expander)
    assert not [b for b in page.button if b.key == f"reopen-{case_id}"]
    assert page.button(key=f"close-{case_id}").label == "إغلاق القضية"


def test_reopening_needs_a_reason_and_writes_nothing_without_one(ui):
    client, open_page = ui
    case_id = new_case(client, "صرف بدل سكن متأخر")
    client.post(f"/yahya/cases/{case_id}/close", json={"reason": "تم"}, headers=HEADERS)
    page = searched(open_page, "بدل سكن")
    press(page, f"reopen-{case_id}")
    assert "اكتب سبب إعادة الفتح" in texts(page)
    assert len(events_of(client, case_id)) == 2


def test_an_open_case_shows_no_reopen_form(ui):
    client, open_page = ui
    case_id = new_case(client, "صرف بدل سكن متأخر")
    page = searched(open_page, "بدل سكن")
    assert not [b for b in page.button if b.key == f"reopen-{case_id}"]


# ---------------------------------------------------------------------- P1 SLA alerts
def p1_case(client, subject="صرف مستحقات متأخرة") -> str:
    return new_case(client, subject, "PAY", deadline="2000-01-03T00:00:00Z")      # long past: P1


def test_a_p1_alert_gets_a_panel_and_its_approval_is_an_event_on_the_case(ui):
    client, open_page = ui
    precedent = closed_case(client, "صرف مستحقات متأخرة لموظف", "صُرفت بأثر رجعي")
    case_id = p1_case(client)
    page = open_page()
    assert page.button(key=f"review-case-{case_id}:generate").label == "توليد مسودة"
    assert "تنبيه مهلة نظامية بأولوية قصوى (P1)" in texts(page)
    before = registry(client)
    press(page, f"review-case-{case_id}:generate")
    assert precedent in texts(page) and registry(client) == before
    assert not page.button(key=f"review-case-{case_id}:approve:link_existing").disabled
    assert not [b for b in page.button if b.label == "اعتماد وقيد معاملة جديدة"]     # a case that exists is not opened again
    press(page, f"review-case-{case_id}:approve:link_existing")
    event = events_of(client, case_id)[-1]
    assert (event.event_type, event.actor, event.policy_version) == ("REVIEW_LINK", "human", POLICY_VERSION)
    assert f"المربوطة بـ: {precedent}" in event.reason and f"السوابق: {precedent}" in event.reason


def test_a_p1_alert_without_a_precedent_can_only_ask_for_a_correction(ui):
    client, open_page = ui
    case_id = p1_case(client)
    page = open_page()
    press(page, f"review-case-{case_id}:generate")
    assert page.button(key=f"review-case-{case_id}:approve:link_existing").disabled
    press(page, f"review-case-{case_id}:approve:request_correction")
    assert events_of(client, case_id)[-1].event_type == "REVIEW_CORRECTION"


def test_an_alert_that_is_not_p1_is_listed_without_a_panel(ui):
    client, open_page = ui
    new_case(client, "موضوع عادي", "PAY", deadline="2099-01-04T00:00:00Z")
    page = open_page()
    page.slider(key="sla_max_days").set_value(10).run()
    assert "لا توجد معاملات مفتوحة" in texts(page) or not [b for b in page.button if b.key and b.key.startswith("review-case-")]


def test_a_backend_that_is_down_is_reported_in_arabic_and_the_page_survives(ui, monkeypatch):
    from utils.api_client import ApiClient, Unreachable

    client, open_page = ui
    document_id = upload_letter(client)
    page = evaluated(open_page)

    def down(self, payload):
        raise Unreachable("http://backend:8000")
    monkeypatch.setattr(ApiClient, "generate_draft", down)
    press(page, f"review-doc-{document_id}:generate")
    assert any("تعذّر توليد المسودة" in e.value for e in page.error)
    assert [b for b in page.button if b.key == f"review-doc-{document_id}:generate"]       # it can be tried again


# ---------------------------------------------------------------------- the text is centralised and unbranded
FORBIDDEN = re.compile(r"جامعة|الطائف|Taif|University|يحيى|Yahya Intelligent", re.IGNORECASE)
ARABIC = re.compile(r"[؀-ۿ]")


def test_the_titles_are_the_agreed_ones_and_nothing_personal_or_institutional_appears():
    from utils import strings
    assert strings.APP_TITLE == "HR Analysis — تحليل الموارد البشرية" and strings.YAHYA_TITLE == "نظام YMG"
    for path in FRONTEND.rglob("*.py"):
        if ".venv" in path.parts or "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not FORBIDDEN.search(node.value), f"{path.name}: {node.value[:60]}"


def test_the_new_panel_keeps_its_arabic_text_in_strings_py():
    for name in ("components/review_panel.py", "utils/api_client.py"):
        tree = ast.parse((FRONTEND / name).read_text(encoding="utf-8"))
        docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                      if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                      and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        literals = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                    and id(n) not in docstrings and ARABIC.search(n.value)]
        assert literals == [], f"{name} has Arabic text outside strings.py: {literals[:2]}"


# ---------------------------------------------------------------------- the human-review queue tab
def test_the_queue_lists_a_document_no_person_has_acted_on_without_evaluating_it_first(ui):
    client, open_page = ui
    document_id = upload_letter(client)
    page = open_page()
    assert "طابور المراجعة البشرية" in [s.value for s in page.subheader]
    assert page.selectbox(key="queue_pick").value == document_id
    assert page.button(key=f"queue-doc-{document_id}:generate").label == "توليد مسودة"
    assert any(m.label == "بانتظار المراجعة" and m.value == "1" for m in page.metric)


def test_an_empty_queue_says_so_and_shows_no_panel(ui):
    client, open_page = ui
    upload_letter(client, domain="COR", subject="إفادة بتسلّم مستند")        # green: never queued
    page = open_page()
    assert "لا توجد مستندات بانتظار المراجعة." in texts(page)
    assert not [b for b in page.button if (b.key or "").startswith("queue-doc-")]


def test_approving_from_the_queue_writes_a_human_event_and_clears_the_item(ui):
    client, open_page = ui
    document_id = upload_letter(client)
    page = open_page()
    press(page, f"queue-doc-{document_id}:generate")
    before = registry(client)
    press(page, f"queue-doc-{document_id}:approve:open_new_case")
    [case_id] = [c[0] for c in registry(client)["cases"] if c not in before["cases"]]
    event = events_of(client, case_id)[0]
    assert (event.ev_id, event.actor, event.policy_version, event.document_id) == ("EV-001", "human", POLICY_VERSION, document_id)
    assert client.get("/yahya/review-queue", headers=HEADERS).json() == []
    assert f"تمت معالجة المستند #{document_id}" in texts(page)
    assert "لا توجد مستندات بانتظار المراجعة." in texts(page)


def test_generating_a_draft_in_the_queue_writes_nothing(ui):
    client, open_page = ui
    document_id = upload_letter(client)
    page = open_page()
    before = registry(client)
    press(page, f"queue-doc-{document_id}:generate")
    assert registry(client) == before
    assert len(client.get("/yahya/review-queue", headers=HEADERS).json()) == 1


def test_the_queue_picks_among_several_documents(ui):
    client, open_page = ui
    first, second = upload_letter(client, subject="تظلم أول"), upload_letter(client, subject="تظلم ثان", name="موظف ثان")
    page = open_page()
    assert page.selectbox(key="queue_pick").options and len(page.selectbox(key="queue_pick").options) == 2
    page.selectbox(key="queue_pick").set_value(second).run()
    assert page.button(key=f"queue-doc-{second}:generate")
    assert not [b for b in page.button if b.key == f"queue-doc-{first}:generate"]


# ---------------------------------------------------------------------- a national ID is never sent in the search
def test_a_national_id_typed_into_the_search_is_not_sent_and_a_warning_shows(ui, monkeypatch):
    client, open_page = ui
    from utils import strings
    sent: list[str] = []
    real_request = client.request

    def spy(method, url, *args, **kwargs):
        if "/yahya/search" in str(url):
            sent.append(str(kwargs.get("params")))
        return real_request(method, url, *args, **kwargs)

    monkeypatch.setattr(client, "request", spy)
    page = open_page()
    page.text_input[-1].set_value("1098765432").run()
    assert not page.exception, page.exception
    assert strings.SEARCH_NATIONAL_ID_WARNING in texts(page)
    assert sent == []
    page.text_input[-1].set_value("LEG-2026-418").run()      # an ordinary query still goes out
    assert sent and "LEG-2026-418" in sent[0] and strings.SEARCH_NATIONAL_ID_WARNING not in texts(page)


def test_the_frontend_and_backend_agree_on_what_a_national_id_looks_like(monkeypatch):
    monkeypatch.syspath_prepend(str(FRONTEND))
    from utils.api_client import looks_like_national_id as frontend_says
    from services.privacy import looks_like_national_id as backend_says
    for text in ("1098765432", "2 098 765 432", "١٠٩٨٧٦٥٤٣٢", "3098765432", "109876543", "10987654321", "LEG-2026-418", "", "رقمي 1098765432 شكراً"):
        assert frontend_says(text) == backend_says(text), text


# ---------------------------------------------------------------------- the draft's national ID is a hash, never shown
def test_a_draft_with_a_national_id_fills_nothing_in_the_field_and_the_hash_goes_with_the_evaluation(ui):
    import hashlib
    from database.models import PersonRecord
    from utils import strings
    client, open_page = ui
    nid = "1098765432"
    nid_hash = hashlib.sha256(nid.encode()).hexdigest()
    with client.app.state.db.session() as session:        # a person who is known only by the ID, under another name
        session.add(PersonRecord(per_id="PER-0042", full_name="اسم سابق مختلف", national_id_hash=nid_hash))
        session.commit()
    upload_letter(client, national_id=nid)

    page = evaluated(open_page)

    assert page.text_input(key="intake_nid").value == ""
    assert strings.INTAKE_NID_FROM_DOCUMENT in texts(page)
    assert page.session_state["last_eval_payload"]["national_id_hash"] == nid_hash
    assert page.session_state["last_eval_payload"]["national_id"] is None
    assert page.session_state["last_eval_result"]["person"]["per_id"] == "PER-0042"
    assert nid not in texts(page) and nid not in str(page.session_state["_loaded_intake_draft"])


def test_an_id_typed_by_the_user_replaces_the_one_from_the_document(ui):
    client, open_page = ui
    upload_letter(client, national_id="1098765432")
    page = open_page()
    page.checkbox[0].check().run()
    page.text_input(key="intake_nid").set_value("2000000001")
    next(b for b in page.button if b.label == EVALUATE).click().run()
    payload = page.session_state["last_eval_payload"]
    assert payload["national_id"] == "2000000001" and payload["national_id_hash"] is None


# ---------------------------------------------------------------------- the upload box
def test_the_upload_asks_for_the_intake_decision_by_default(ui):
    client, _ = ui
    from utils.api_client import ApiClient
    api = ApiClient("http://testserver", API_KEY, client=client)
    client.app.state.extractor.drafts = []
    client.app.state.extractor.intake_draft = IntakeDraftExtraction(domain="COR", full_name="س", subject="خطاب", confidence=0.99)

    accepted = api.upload("a.docx", _non_tabular_docx_bytes("خطاب جديد"))

    assert accepted["duplicate"] is False
    assert client.get(f"/documents/{accepted['document_id']}/intake-draft", headers=HEADERS).json()["auto_intake"] is True


def test_a_duplicate_upload_says_which_document_already_holds_the_file(ui, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from components import upload_widget
    from utils import strings
    client, _ = ui
    from utils.api_client import ApiClient
    api = ApiClient("http://testserver", API_KEY, client=client)
    client.app.state.extractor.drafts = []
    client.app.state.extractor.intake_draft = IntakeDraftExtraction(domain="COR", full_name="س", subject="خطاب", confidence=0.99)
    data = _non_tabular_docx_bytes("خطاب مكرر")
    first = api.upload("a.docx", data)["document_id"]

    shown: list[tuple[str, str]] = []
    note = lambda kind: (lambda message, *a, **k: shown.append((kind, message)))
    fake = SimpleNamespace(
        subheader=lambda *a, **k: None, form=lambda *a, **k: nullcontext(), warning=note("warning"),
        file_uploader=lambda *a, **k: [SimpleNamespace(name="again.docx", getvalue=lambda: data)],
        form_submit_button=lambda *a, **k: True, success=note("success"), info=note("info"), error=note("error"))
    monkeypatch.setattr(upload_widget, "st", fake)

    assert upload_widget.render_upload(api) is True
    assert shown == [("info", strings.UPLOAD_DUPLICATE.format(name="again.docx", document_id=first))]

