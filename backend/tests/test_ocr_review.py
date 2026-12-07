"""A value read from a scan is no surer than the OCR that read it, and a document the OCR was unsure of (< 0.95) is
flagged for review and never registers itself. Digital documents are never touched by any of this."""
from __future__ import annotations

import dataclasses
import io
import sqlite3

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from core.schemas import FieldDraft, IntakeDraftExtraction, IntakeEvaluationResult
from database.connection import Database
from document_processing import OcrResult, ScannedPage, parse_document
from document_processing.llm_extractor import cap_by_ocr
from main import create_app
from services.policy_gate import evaluate_policy_gate, needs_ocr_review
from tests import samples
from tests.conftest import HEADERS, FakeExtractor
from tests.test_documents_api import _non_tabular_docx_bytes, upload

# One employee whose arithmetic holds (5000 + 500 - 200 = 5300), written on the page as the OCR read it.
PAYROLL_TEXT = "Ahmed Ali E001 5000 500 200 5300"
FIELDS = {"employee_name": "Ahmed Ali", "employee_id": "E001", "basic_salary": "5000", "allowances": "500",
          "deductions": "200", "net_salary": "5300"}


def drafts(confidence=0.95) -> list[FieldDraft]:
    return [FieldDraft(record_index=0, field_name=name, value=value, confidence=confidence)
            for name, value in FIELDS.items()]


def scan(text=PAYROLL_TEXT, confidence=0.62):
    return lambda png: OcrResult(text, confidence)


def must_not_ocr(png: bytes):
    raise AssertionError("a digital document must never be sent to OCR")


def process(settings, name, data, *, ocr_page, extractor=None, auto_intake=True):
    """Upload one file, wait for it (the test client runs the background task), and return what the API says."""
    extractor = extractor or FakeExtractor(drafts=drafts())
    with TestClient(create_app(settings, extractor=extractor, ocr_page=ocr_page)) as client:
        response = client.post("/documents/upload", params={"auto_intake": auto_intake},
                               files={"file": (name, data)}, headers=HEADERS)
        document_id = response.json()["document_id"]
        document = client.get(f"/documents/{document_id}", headers=HEADERS).json()
        fields = client.get(f"/documents/{document_id}/extracted_fields", headers=HEADERS).json()
        draft = client.get(f"/documents/{document_id}/intake-draft", headers=HEADERS)
    return document, {f["field_name"]: f["confidence"] for f in fields}, draft.json() if draft.status_code == 200 else None


# ---------------------------------------------------------------------- a low-confidence scan, consistent arithmetic
def test_a_low_confidence_scan_with_consistent_arithmetic_goes_to_human_review(settings):
    document, confidences, draft = process(settings, "scan.pdf", samples.scanned_pdf_bytes(), ocr_page=scan(confidence=0.62))

    assert document["status"] == "completed"
    assert document["ocr_confidence"] == pytest.approx(0.62) and document["review_flag"] is True
    assert set(confidences.values()) == {0.62}          # every field is capped at the page: 0.95 -> 0.62, arithmetic or not

    policy = draft["policy"]
    assert policy["path"] == "human_review" and policy["recommended_action"] == "request_correction"
    assert "ocr:below_threshold" in policy["reasons"] and "confidence:below_threshold" in policy["reasons"]
    assert not any(reason.startswith("payroll_warnings") for reason in policy["reasons"])   # the arithmetic was fine


@pytest.mark.parametrize("name, make", [
    ("sheet.csv", samples.csv_bytes),
    ("sheet.xlsx", samples.xlsx_bytes),
    ("sheet.docx", samples.docx_bytes),
    ("sheet.pdf", samples.pdf_bytes),
], ids=["csv", "xlsx", "docx", "digital pdf"])
def test_digital_documents_keep_their_confidence_and_register_by_themselves(settings, name, make):
    document, confidences, draft = process(settings, name, make(), ocr_page=must_not_ocr)

    assert document["status"] == "completed"
    assert document["ocr_confidence"] is None and document["review_flag"] is False
    assert set(confidences.values()) == {0.95}          # not lowered by anything
    assert draft["policy"]["path"] == "auto_register" and draft["policy"]["reasons"] == []


@pytest.mark.parametrize("ocr_confidence", [0.0, 0.5, 0.94, 0.949])
def test_an_ocr_confidence_under_point_ninety_five_flags_the_document(settings, ocr_confidence):
    document, _, draft = process(settings, "scan.pdf", samples.scanned_pdf_bytes(), ocr_page=scan(confidence=ocr_confidence))
    assert document["review_flag"] is True
    assert draft["policy"]["path"] == "human_review" and "ocr:below_threshold" in draft["policy"]["reasons"]


@pytest.mark.parametrize("ocr_confidence", [0.95, 0.97, 1.0])
def test_a_scan_the_ocr_was_sure_of_is_neither_flagged_nor_capped(settings, ocr_confidence):
    document, confidences, draft = process(settings, "scan.pdf", samples.scanned_pdf_bytes(),
                                           ocr_page=scan(confidence=ocr_confidence))
    assert document["review_flag"] is False and document["ocr_confidence"] == pytest.approx(ocr_confidence)
    assert set(confidences.values()) == {0.95}
    assert draft["policy"]["path"] == "auto_register"


def test_the_ocr_rule_holds_even_when_the_model_claims_high_confidence(settings):
    """A letter (no table): its confidence is the model's own claim, 0.99. The scan under it was read at 0.70."""
    letter = IntakeDraftExtraction(domain="COR", full_name="مشاعل الحارثي", subject="خطاب إحالة", confidence=0.99)
    extractor = FakeExtractor(drafts=[], intake_draft=letter)
    document, _, draft = process(settings, "letter.pdf", samples.scanned_pdf_bytes(), ocr_page=scan("خطاب", 0.70),
                                 extractor=extractor)

    assert document["review_flag"] is True
    assert draft["confidence"] == pytest.approx(0.70)                       # the claim is capped at the scan
    assert draft["policy"]["path"] == "human_review"
    assert draft["policy"]["reasons"] == ["confidence:below_threshold", "ocr:below_threshold"]


def test_a_letter_that_is_digital_keeps_the_models_confidence(settings):
    letter = IntakeDraftExtraction(domain="COR", full_name="مشاعل الحارثي", subject="خطاب إحالة", confidence=0.99)
    document, _, draft = process(settings, "letter.docx", _non_tabular_docx_bytes("خطاب إحالة"), ocr_page=must_not_ocr,
                                 extractor=FakeExtractor(drafts=[], intake_draft=letter))
    assert document["review_flag"] is False
    assert draft["confidence"] == pytest.approx(0.99) and draft["policy"]["path"] == "auto_register"


# ---------------------------------------------------------------------- no OCR confidence, no change
def test_a_reader_that_gives_no_confidence_changes_nothing(settings):
    document, confidences, draft = process(settings, "scan.pdf", samples.scanned_pdf_bytes(), ocr_page=lambda png: PAYROLL_TEXT)
    assert document["ocr_confidence"] is None and document["review_flag"] is False
    assert set(confidences.values()) == {0.95} and draft["policy"]["path"] == "auto_register"


class VisionExtractor(FakeExtractor):
    def read_page(self, png: bytes) -> str:
        return PAYROLL_TEXT


def test_a_page_re_read_by_the_vision_model_is_flagged_and_goes_to_a_person(settings):
    vlm_settings = dataclasses.replace(settings, vlm_model="vision-test")
    document, confidences, draft = process(vlm_settings, "scan.pdf", samples.scanned_pdf_bytes(),
                                           ocr_page=scan("blurry", 0.42), extractor=VisionExtractor(drafts=drafts()))
    assert document["ocr_confidence"] is None                      # Tesseract's score says nothing about the model's text
    assert document["review_flag"] is True                         # until the model is calibrated on real documents
    assert set(confidences.values()) == {0.95}                     # the fields are not capped by a score nobody measured
    assert draft["policy"]["path"] == "human_review" and draft["policy"]["reasons"] == ["ocr:vlm_reread"]


# ---------------------------------------------------------------------- a PDF with a digital page and a scanned one
def mixed_pdf_bytes() -> bytes:
    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), "Ahmed Ali E001 payroll sheet June")        # has a text layer
    picture = io.BytesIO()
    Image.new("RGB", (200, 80), "white").save(picture, "PNG")
    pdf.new_page().insert_image(pymupdf.Rect(72, 72, 272, 152), stream=picture.getvalue())   # only a picture
    return pdf.tobytes()


def test_only_the_values_written_on_the_scanned_page_are_capped(settings):
    mixed = [FieldDraft(record_index=0, field_name="employee_name", value="Ahmed Ali", confidence=0.95),
             FieldDraft(record_index=0, field_name="net_salary", value="5300", confidence=0.95)]
    document, confidences, draft = process(settings, "mixed.pdf", mixed_pdf_bytes(), ocr_page=scan("net 5300", 0.60),
                                           extractor=FakeExtractor(drafts=mixed))

    assert confidences == {"employee_name": 0.95, "net_salary": 0.60}      # the name is on the digital page
    assert document["review_flag"] is True                                  # but the document is still OCR-derived
    assert draft["policy"]["path"] == "human_review"


def test_the_parser_records_each_scanned_page_and_the_lowest_confidence(tmp_path):
    path = tmp_path / "two_scans.pdf"
    pdf = pymupdf.open()
    picture = io.BytesIO()
    Image.new("RGB", (200, 80), "white").save(picture, "PNG")
    for _ in range(2):
        pdf.new_page().insert_image(pymupdf.Rect(72, 72, 272, 152), stream=picture.getvalue())
    path.write_bytes(pdf.tobytes())
    reads = iter([OcrResult("page one", 0.91), OcrResult("page two", 0.73)])

    parsed = parse_document(path, "PDF", lambda png: next(reads))

    assert [(p.number, p.text, p.confidence) for p in parsed.scanned_pages] == [(1, "page one", 0.91), (2, "page two", 0.73)]
    assert parsed.ocr_pages == 2 and parsed.ocr_confidence == 0.73


def test_a_digital_file_has_no_ocr_confidence(tmp_path):
    path = tmp_path / "plain.csv"
    path.write_bytes(samples.csv_bytes())
    parsed = parse_document(path, "CSV")
    assert parsed.scanned_pages == [] and parsed.ocr_confidence is None


# ---------------------------------------------------------------------- the capping rule on its own
def draft(field, value, confidence=0.95) -> FieldDraft:
    return FieldDraft(record_index=0, field_name=field, value=value, confidence=confidence)


def confidences_of(result) -> list[float]:
    return [d.confidence for d in result]


def test_a_value_is_capped_at_the_lowest_page_it_is_written_on():
    pages = [ScannedPage(1, "Net 5300", 0.90), ScannedPage(2, "Net 5300 again", 0.70), ScannedPage(3, "nothing", 0.10)]
    assert confidences_of(cap_by_ocr([draft("net_salary", "5300")], pages)) == [0.70]


def test_a_value_not_written_on_any_scanned_page_is_left_alone():
    assert confidences_of(cap_by_ocr([draft("employee_name", "Sara Omar")], [ScannedPage(1, "Ahmed Ali", 0.2)])) == [0.95]


def test_a_number_is_matched_as_a_whole_number_not_as_part_of_another():
    result = cap_by_ocr([draft("allowances", "500"), draft("net_salary", "5000")], [ScannedPage(1, "Basic 5000", 0.3)])
    assert confidences_of(result) == [0.95, 0.3]            # 500 is not found inside 5000


def test_arabic_digits_on_the_page_match_the_value():
    assert confidences_of(cap_by_ocr([draft("net_salary", "5300")], [ScannedPage(1, "الصافي ٥٣٠٠", 0.5)])) == [0.5]


def test_the_cap_never_raises_a_confidence():
    assert confidences_of(cap_by_ocr([draft("net_salary", "5300", 0.4)], [ScannedPage(1, "5300", 0.9)])) == [0.4]


@pytest.mark.parametrize("pages", [
    [],
    [ScannedPage(1, "5300", None)],                          # a reader that gave no confidence
    [ScannedPage(1, "5300", 0.2, source="vlm")],             # re-read by the vision model
], ids=["no scanned page", "no confidence", "vision model"])
def test_nothing_is_capped_without_a_tesseract_confidence(pages):
    original = [draft("net_salary", "5300")]
    assert cap_by_ocr(original, pages) == original


def test_the_inputs_are_not_modified():
    original = [draft("net_salary", "5300")]
    cap_by_ocr(original, [ScannedPage(1, "5300", 0.3)])
    assert original[0].confidence == 0.95


# ---------------------------------------------------------------------- the gate on its own
def gate(ocr_confidence, decision="NO_MATCH"):
    evaluation = IntakeEvaluationResult(decision=decision, suggested_priority="P2", reason="test")
    return evaluate_policy_gate(evaluation, 0.97, [], "PAY", 1000.0, ocr_confidence=ocr_confidence)


@pytest.mark.parametrize("ocr_confidence, review", [(None, False), (1.0, False), (0.95, False), (0.9499, True), (0.0, True)])
def test_the_ocr_threshold_is_point_ninety_five(ocr_confidence, review):
    assert needs_ocr_review(ocr_confidence) is review
    assert (gate(ocr_confidence).path == "human_review") is review


def test_an_ocr_doubt_is_a_reason_and_asks_for_a_correction_first():
    decision = gate(0.80, decision="SIMILAR_FOUND")
    assert decision.reasons == ["decision:SIMILAR_FOUND", "ocr:below_threshold"]
    assert decision.recommended_action == "request_correction"      # doubtful data before where it goes


def test_without_an_ocr_confidence_the_gate_is_as_before():
    assert gate(None).path == "auto_register" and gate(None).reasons == []


# ---------------------------------------------------------------------- the database
def test_an_old_database_gets_the_ocr_columns_and_its_documents_are_not_flagged(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE documents (id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT NOT NULL, file_type TEXT NOT NULL,
            file_size INTEGER NOT NULL, stored_path TEXT NOT NULL, upload_date DATETIME NOT NULL,
            status TEXT NOT NULL, error_message TEXT);
        INSERT INTO documents (filename, file_type, file_size, stored_path, upload_date, status)
            VALUES ('a.pdf', 'PDF', 1, 'x.pdf', '2026-01-01 00:00:00', 'completed');
    """)
    old.commit()
    old.close()

    for _ in range(2):
        database = Database(f"sqlite:///{path}")
        database.create_tables()
        database.dispose()

    check = sqlite3.connect(path)
    columns = {row[1] for row in check.execute("PRAGMA table_info(documents)")}
    assert {"ocr_confidence", "review_flag"} <= columns
    assert check.execute("SELECT ocr_confidence, review_flag FROM documents").fetchall() == [(None, 0)]
    check.close()
