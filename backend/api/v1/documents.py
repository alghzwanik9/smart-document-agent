"""Document endpoints: upload (processed in the background), list, details, extracted fields, correct a field
(each correction is also recorded as a learning example), export with the corrections, delete."""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import re
import uuid
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator, Sequence
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, UploadFile
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.schemas import (DocumentIntakeDraftOut, DocumentOut, DocumentPage, ExtractedFieldOut, FieldCorrection,
                          IntakeDraftExtraction, IntakeEvaluationRequest, IntakeEvaluationResult, PayrollRecord,
                          PolicyDecision, UploadAccepted, ValidationWarning, format_amount, parse_amount)
from core.security import UploadRejected, require_api_key, safe_filename, validate_upload
from database.models import CaseRecord, Document, DocumentIntakeDraft, ExtractedField
from document_processing import ProcessingError, parse_document
from document_processing.exporter import ExportError, export_document
from document_processing.llm_extractor import NUMERIC_FIELDS, cap_by_ocr
from document_processing.table_extractor import run_deterministic_quality_checks
from services.intake_matcher import evaluate_intake, new_case_event
from services.policy_gate import evaluate_policy_gate, needs_ocr_review
from services.privacy import hash_national_id_for

# A document in one of these states already stands for its bytes; a failed one may be uploaded again.
_DEDUP_STATUSES = ("pending", "processing", "completed")

# Payroll sheets are the PAY domain: their corrections are recorded under it and only it is offered back to the model.
EXTRACTION_DOMAIN = "PAY"

log = logging.getLogger("api.documents")

MAX_PAGE_SIZE = 100
router = APIRouter(dependencies=[Depends(require_api_key)])


def get_session(request: Request) -> Iterator[Session]:
    session = request.app.state.db.session()
    try:
        yield session
    finally:
        session.close()


def _stored_file(settings, stored_path: str) -> Path | None:
    """The original file inside the storage folder, or None if the name would lead anywhere else."""
    root = settings.storage_dir.resolve()
    path = (root / stored_path).resolve()
    return path if path.parent == root else None


def _get_or_404(session: Session, document_id: int) -> Document:
    document = session.get(Document, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return document


# ---------------------------------------------------------------------- background processing
def _build_payroll_intake_draft(document: Document, drafts) -> IntakeDraftExtraction:
    first = {d.field_name: d.value for d in drafts if d.record_index == 0}
    amount = parse_amount(first.get("net_salary")) if first.get("net_salary") else None
    return IntakeDraftExtraction(
        domain="PAY",
        employee_number=first.get("employee_id"),
        full_name=first.get("employee_name"),
        subject=f"كشف رواتب: {document.filename}",
        monetary_amount=amount,
        confidence=min((d.confidence for d in drafts if d.confidence is not None), default=None),
    )


def _payroll_warnings(drafts) -> list[ValidationWarning]:
    """The deterministic quality checks over the records the drafts describe (the extractor hands back fields only)."""
    by_record: dict[int, dict[str, str]] = defaultdict(dict)
    for d in drafts:
        by_record[d.record_index][d.field_name] = d.value
    records: list[PayrollRecord] = []
    warnings: list[ValidationWarning] = []
    for index, values in sorted(by_record.items()):
        try:
            records.append(PayrollRecord(**values))
        except (ValidationError, ValueError):
            warnings.append(ValidationWarning(warning_type="unreadable_record", record_index=index,
                                              message="The record has a value that could not be read"))
    return warnings + run_deterministic_quality_checks(records)


def _decide(session: Session, document: Document, intake_draft: IntakeDraftExtraction, national_id_hash: str | None,
            payroll_warnings: Sequence, vlm_reread: bool) -> tuple[str, str]:
    """The evaluation and the policy decision for an intake, as the JSON that is stored. Deterministic: no model is asked.
    The national ID is only ever looked at through its hash."""
    eval_req = IntakeEvaluationRequest(
        employee_number=intake_draft.employee_number,
        full_name=intake_draft.full_name or "غير محدد",
        national_id_hash=national_id_hash,
        subject=intake_draft.subject or document.filename,
        reference_number=intake_draft.reference_number,
        monetary_amount=intake_draft.monetary_amount,
        statutory_deadline=intake_draft.statutory_deadline,
        domain=intake_draft.domain,
        document_id=document.id,
    )
    eval_result = evaluate_intake(session, eval_req)
    policy = evaluate_policy_gate(eval_result, intake_draft.confidence, payroll_warnings,
                                  intake_draft.domain, intake_draft.monetary_amount,
                                  ocr_confidence=document.ocr_confidence, vlm_reread=vlm_reread)
    return json.dumps(eval_result.model_dump(mode="json"), ensure_ascii=False), policy.model_dump_json()


def _save_intake_draft(
    session: Session,
    document: Document,
    intake_draft: IntakeDraftExtraction,
    auto_intake: bool,
    payroll_warnings: Sequence = (),
    vlm_reread: bool = False,
) -> None:
    national_id_hash = hash_national_id_for(session, intake_draft.national_id)     # the digits go no further than this line
    evaluation_json: str | None = None
    policy_json: str | None = None
    if auto_intake:
        evaluation_json, policy_json = _decide(session, document, intake_draft, national_id_hash,
                                               payroll_warnings, vlm_reread)

    session.add(
        DocumentIntakeDraft(
            document_id=document.id,
            domain=intake_draft.domain,
            employee_number=intake_draft.employee_number,
            full_name=intake_draft.full_name,
            national_id_hash=national_id_hash,
            subject=intake_draft.subject,
            reference_number=intake_draft.reference_number,
            monetary_amount=intake_draft.monetary_amount,
            statutory_deadline=intake_draft.statutory_deadline,
            confidence=intake_draft.confidence,
            auto_intake=auto_intake,
            evaluation_json=evaluation_json,
            policy_json=policy_json,
        )
    )


def process_document(state, document_id: int, auto_intake: bool = False) -> None:
    """Reads the stored file, extracts the fields (or intake draft) and records the outcome. Never raises."""
    session = state.db.session()
    try:
        document = session.get(Document, document_id)
        if document is None:
            return
        document.status = "processing"
        session.commit()
        try:
            path = _stored_file(state.settings, document.stored_path)
            if path is None or not path.is_file():
                raise ProcessingError("The stored file is missing")
            parsed = parse_document(path, document.file_type, state.ocr_page)
            document.ocr_confidence = parsed.ocr_confidence                 # None for anything that was not scanned
            document.review_flag = needs_ocr_review(parsed.ocr_confidence) or parsed.vlm_reread
            # Payroll extraction only learns from payroll corrections: the examples are filtered by domain in the index.
            examples_for = functools.partial(state.learning.examples_for, domain=EXTRACTION_DOMAIN)
            drafts = cap_by_ocr(state.extractor.extract(parsed.text, examples_for, state.layouts),
                                parsed.scanned_pages)
            if drafts:
                session.add_all(
                    ExtractedField(
                        document_id=document.id, record_index=draft.record_index, field_name=draft.field_name,
                        original_value=draft.value, confidence=draft.confidence,
                        extraction_model_version=state.settings.llm_model or None,
                    )
                    for draft in drafts
                )
                if auto_intake:
                    _save_intake_draft(session, document, _build_payroll_intake_draft(document, drafts), True,
                                       _payroll_warnings(drafts), parsed.vlm_reread)
            else:
                extract_intake_fn = getattr(state.extractor, "extract_intake_draft", None)
                intake_draft = extract_intake_fn(parsed.text) if callable(extract_intake_fn) else None
                has_data = intake_draft is not None and any([
                    intake_draft.subject,
                    intake_draft.full_name,
                    intake_draft.reference_number,
                    intake_draft.employee_number,
                    intake_draft.national_id,
                    intake_draft.monetary_amount is not None,
                ])
                if not has_data:
                    raise ProcessingError("No payroll record was found in the document")
                if parsed.ocr_confidence is not None and intake_draft.confidence is not None:
                    intake_draft.confidence = min(intake_draft.confidence, parsed.ocr_confidence)
                _save_intake_draft(session, document, intake_draft, auto_intake, vlm_reread=parsed.vlm_reread)
            document.status, document.error_message = "completed", None
        except ProcessingError as exc:
            session.rollback()
            _mark_failed(session, document_id, str(exc))
            return
        except Exception as exc:   # the message carries the type only: it must never carry document text
            log.error("Processing document %s failed: %s", document_id, type(exc).__name__)
            session.rollback()
            _mark_failed(session, document_id, f"Processing failed unexpectedly ({type(exc).__name__})")
            return
        session.commit()
    finally:
        session.close()


def ensure_intake_decision(state, document_id: int) -> None:
    """For a document uploaded again with `auto_intake`: completes the decision the first upload did not make. Nothing is
    read from the file again and no model is asked. A payroll sheet's draft is rebuilt from its extracted fields (a
    correction wins over the original); any other document already has its draft, which is only evaluated. A document
    that already has a policy decision is left as it is. Never raises."""
    session = state.db.session()
    try:
        document = session.get(Document, document_id)
        if document is None or document.status != "completed":
            return
        draft = document.intake_draft
        if draft is not None and draft.policy_json:
            return
        # review_flag is "OCR in doubt or re-read by the vision model": what is left once the OCR part is taken away
        vlm_reread = document.review_flag and not needs_ocr_review(document.ocr_confidence)
        if draft is None:
            if not document.fields:
                return
            rows = [SimpleNamespace(record_index=f.record_index, field_name=f.field_name, confidence=f.confidence,
                                    value=(f.corrected_value if f.is_corrected else f.original_value) or "")
                    for f in document.fields]
            _save_intake_draft(session, document, _build_payroll_intake_draft(document, rows), True,
                               _payroll_warnings(rows), vlm_reread)
        else:
            stored = IntakeDraftExtraction(
                domain=draft.domain, employee_number=draft.employee_number, full_name=draft.full_name,
                subject=draft.subject, reference_number=draft.reference_number,
                monetary_amount=draft.monetary_amount, statutory_deadline=draft.statutory_deadline,
                confidence=draft.confidence)
            draft.evaluation_json, draft.policy_json = _decide(session, document, stored, draft.national_id_hash,
                                                               (), vlm_reread)
            draft.auto_intake = True
        session.commit()
    except Exception as exc:   # the type only: a message could carry document text
        log.error("Completing the intake decision of document %s failed: %s", document_id, type(exc).__name__)
        session.rollback()
    finally:
        session.close()


def _mark_failed(session: Session, document_id: int, message: str) -> None:
    document = session.get(Document, document_id)
    if document is not None:    # it may have been deleted while it was being processed
        document.status, document.error_message = "failed", message
        session.commit()


# ---------------------------------------------------------------------- endpoints
@router.post("/documents/upload", status_code=202, response_model=UploadAccepted)
def upload_document(request: Request, response: Response, background: BackgroundTasks, file: UploadFile,
                    auto_intake: bool = Query(False),
                    session: Session = Depends(get_session)) -> UploadAccepted:
    settings = request.app.state.settings
    data = file.file.read(settings.max_upload_bytes + 1)
    try:
        file_type, extension = validate_upload(file.filename or "", data, settings.max_upload_bytes)
    except UploadRejected as rejected:
        raise HTTPException(status_code=rejected.status_code, detail=rejected.message) from rejected

    file_sha256 = hashlib.sha256(data).hexdigest()
    earlier = session.scalar(
        select(Document).where(Document.file_sha256 == file_sha256, Document.status.in_(_DEDUP_STATUSES))
        .order_by(Document.id).limit(1)
    )
    if earlier is not None:      # the same bytes again: link to the document that already stands for them
        response.status_code = 200
        if auto_intake and earlier.status == "completed":
            background.add_task(ensure_intake_decision, request.app.state, earlier.id)
        return UploadAccepted(document_id=earlier.id, status=earlier.status, duplicate=True)

    stored_name = f"{uuid.uuid4().hex}{extension}"
    stored = settings.storage_dir / stored_name
    stored.write_bytes(data)
    try:
        document = Document(filename=safe_filename(file.filename), file_type=file_type,
                            file_size=len(data), stored_path=stored_name, status="pending",
                            file_sha256=file_sha256)
        session.add(document)
        session.commit()
    except Exception:
        stored.unlink(missing_ok=True)
        raise
    background.add_task(process_document, request.app.state, document.id, auto_intake)
    return UploadAccepted(document_id=document.id, status=document.status)


@router.get("/documents", response_model=DocumentPage)
def list_documents(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=MAX_PAGE_SIZE),
                   session: Session = Depends(get_session)) -> DocumentPage:
    total = session.scalar(select(func.count()).select_from(Document)) or 0
    rows = session.scalars(
        select(Document).order_by(Document.id.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    return DocumentPage(items=[DocumentOut.model_validate(r) for r in rows], total=total,
                        page=page, page_size=page_size)


@router.get("/documents/{document_id}", response_model=DocumentOut)
def get_document(document_id: int, session: Session = Depends(get_session)) -> Document:
    return _get_or_404(session, document_id)


@router.get("/documents/{document_id}/extracted_fields", response_model=list[ExtractedFieldOut])
def get_extracted_fields(document_id: int, session: Session = Depends(get_session)) -> list[ExtractedField]:
    return _get_or_404(session, document_id).fields


@router.get("/documents/{document_id}/intake-draft", response_model=DocumentIntakeDraftOut)
def get_intake_draft(document_id: int, session: Session = Depends(get_session)) -> DocumentIntakeDraftOut:
    document = _get_or_404(session, document_id)
    draft = document.intake_draft
    if draft is None:
        raise HTTPException(status_code=404, detail="Intake draft not found")
    evaluation = (
        IntakeEvaluationResult.model_validate_json(draft.evaluation_json)
        if draft.evaluation_json
        else None
    )
    policy = PolicyDecision.model_validate_json(draft.policy_json) if draft.policy_json else None
    return DocumentIntakeDraftOut(
        document_id=draft.document_id,
        domain=draft.domain,
        employee_number=draft.employee_number,
        full_name=draft.full_name,
        national_id_hash=draft.national_id_hash,
        subject=draft.subject,
        reference_number=draft.reference_number,
        monetary_amount=draft.monetary_amount,
        statutory_deadline=draft.statutory_deadline,
        confidence=draft.confidence,
        auto_intake=draft.auto_intake,
        evaluation=evaluation,
        policy=policy,
        created_at=draft.created_at,
    )


@router.put("/documents/{document_id}/fields/{field_id}", response_model=ExtractedFieldOut)
def correct_field(document_id: int, field_id: int, body: FieldCorrection, request: Request,
                  session: Session = Depends(get_session)) -> ExtractedField:
    field = session.get(ExtractedField, field_id)
    if field is None or field.document_id != document_id:
        raise HTTPException(status_code=404, detail="Field not found")
    value = body.corrected_value.strip()
    if field.field_name in NUMERIC_FIELDS and value:
        try:
            amount = parse_amount(value)
        except ValueError:
            amount = None
        if amount is None:
            raise HTTPException(status_code=422, detail=f"{field.field_name} must be a number")
        value = format_amount(amount)
    old_val = field.corrected_value if field.is_corrected else field.original_value
    learning = request.app.state.learning
    if value == (field.original_value or ""):       # the original put back: nothing is corrected any more
        field.corrected_value, field.is_corrected = None, False
        learning.forget_field(session, field.id)
    else:
        field.corrected_value, field.is_corrected = value, True
        doc = field.document
        doc_domain = doc.intake_draft.domain if doc and doc.intake_draft else EXTRACTION_DOMAIN
        learning.record(session, field, verified=True, domain=doc_domain)

    # Rule 7 Append-Only Audit Trail: link to CaseRecord if document is associated with any case
    linked_cases = session.scalars(select(CaseRecord).where(CaseRecord.document_id == document_id)).all()
    for case in linked_cases:
        session.add(new_case_event(
            session, case.case_id,
            event_type="FIELD_UPDATE",
            description=f"Updated extracted field '{field.field_name}'",
            old_value=str(old_val) if old_val is not None else None,
            new_value=str(value) if value is not None else None,
            reason=body.reason or "Document field correction",
            actor="human",
            document_id=document_id,
        ))

    session.commit()
    return field


@router.get("/documents/{document_id}/export")
def export_corrected(document_id: int, request: Request, format: str | None = Query(None),
                     session: Session = Depends(get_session)) -> Response:
    document = _get_or_404(session, document_id)
    if document.status != "completed":
        raise HTTPException(status_code=409, detail="The document has not been processed successfully")
    path = _stored_file(request.app.state.settings, document.stored_path)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="The original file is missing")
    try:
        result = export_document(path, document.file_type, document.fields, format)
    except ExportError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    headers = {"Content-Disposition": _attachment(f"{Path(document.filename).stem}_corrected.{result.extension}")}
    if result.unplaced:
        headers["X-Export-Unplaced"] = ",".join(str(field_id) for field_id in result.unplaced)
    return Response(content=result.data, media_type=result.media_type, headers=headers)


def _attachment(filename: str) -> str:
    """A Content-Disposition value; the UTF-8 form carries Arabic names, the ASCII one is for old clients."""
    ascii_name = re.sub(r'[^A-Za-z0-9._-]', "_", filename)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: int, request: Request, session: Session = Depends(get_session)) -> None:
    document = _get_or_404(session, document_id)
    path = _stored_file(request.app.state.settings, document.stored_path)
    request.app.state.learning.forget_document(session, document.id)
    session.delete(document)
    session.commit()
    if path is not None:
        path.unlink(missing_ok=True)
