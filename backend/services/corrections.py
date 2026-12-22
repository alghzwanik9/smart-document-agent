"""Correcting an extracted field and checking a document's stored fields, shared by the API and the local agent so both
go through the same rules: numbers are validated, the learning store is told, and a linked case gets an audit event."""
from __future__ import annotations

from collections import defaultdict
from typing import Sequence

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.schemas import PayrollRecord, ValidationWarning, format_amount, parse_amount
from database.models import CaseRecord, ExtractedField
from document_processing.llm_extractor import NUMERIC_FIELDS
from document_processing.table_extractor import run_deterministic_quality_checks
from services.intake_matcher import new_case_event

# Payroll sheets are the PAY domain: their corrections are recorded under it and only it is offered back to the model.
EXTRACTION_DOMAIN = "PAY"


class InvalidCorrection(ValueError):
    """The corrected value cannot be stored for that field (a non-number for an amount)."""


def apply_field_correction(session: Session, learning, field: ExtractedField, corrected_value: str,
                           reason: str | None = None) -> ExtractedField:
    """Sets `field`'s corrected value (or clears it when the original is put back), records the correction for learning
    and appends a FIELD_UPDATE event to every case linked to the document. The caller commits."""
    value = corrected_value.strip()
    if field.field_name in NUMERIC_FIELDS and value:
        try:
            amount = parse_amount(value)
        except ValueError:
            amount = None
        if amount is None:
            raise InvalidCorrection(f"{field.field_name} must be a number")
        value = format_amount(amount)
    old_val = field.corrected_value if field.is_corrected else field.original_value
    if value == (field.original_value or ""):       # the original put back: nothing is corrected any more
        field.corrected_value, field.is_corrected = None, False
        learning.forget_field(session, field.id)
    else:
        field.corrected_value, field.is_corrected = value, True
        doc = field.document
        doc_domain = doc.intake_draft.domain if doc and doc.intake_draft else EXTRACTION_DOMAIN
        learning.record(session, field, verified=True, domain=doc_domain)

    # Rule 7 Append-Only Audit Trail: link to CaseRecord if document is associated with any case
    linked_cases = session.scalars(select(CaseRecord).where(CaseRecord.document_id == field.document_id)).all()
    for case in linked_cases:
        session.add(new_case_event(
            session, case.case_id,
            event_type="FIELD_UPDATE",
            description=f"Updated extracted field '{field.field_name}'",
            old_value=str(old_val) if old_val is not None else None,
            new_value=str(value) if value is not None else None,
            reason=reason or "Document field correction",
            actor="human",
            document_id=field.document_id,
        ))
    return field


def payroll_warnings(drafts: Sequence) -> list[ValidationWarning]:
    """The deterministic quality checks over the records the drafts describe (anything with `record_index`,
    `field_name` and `value`; the extractor hands back fields only)."""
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
