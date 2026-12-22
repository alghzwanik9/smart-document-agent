"""The agent's memory is the system's own learning, not a file of its own, so what the agent learns changes the next
extraction and what the system learned is what the agent sees:

- `column_aliases`: which payroll field a column title holds. Read from the built-in titles (`SYNONYMS`), the layouts
  stored in `layout_mappings`, and the fuzzy matcher (a suggestion only). A confirmed title is written into the stored
  layout of the document's table, which the extractor reads before the titles.
- `value_mappings`: what a wrong value should read. Read from the verified corrections in `feedback_loop`. A confirmed
  one is applied to the document's fields through the same path as a correction in the review screen (learning store,
  audit trail of linked cases).
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select

from agent.context import AgentContext, ToolInputError
from core.schemas import PAYROLL_FIELDS
from database.models import ExtractedField, FeedbackLoop
from document_processing.table_extractor import (
    Mapping,
    Table,
    fingerprint,
    infer_mapping_by_arithmetic,
    map_by_fuzzy_headers,
    map_by_synonyms,
    sufficient,
)
from document_processing.table_extractor import _key as title_key
from services.corrections import InvalidCorrection, apply_field_correction

CATEGORIES = ("column_aliases", "value_mappings")


@dataclass(frozen=True)
class MemoryHit:
    canonical_value: str
    source: str             # synonyms | stored_layout | fuzzy | correction
    confirmed: bool         # False for a fuzzy guess: the agent must ask before relying on it
    detail: str = ""


def normalize(text: str | None) -> str:
    """Surrounding spaces dropped and inner runs of whitespace collapsed to one space."""
    return " ".join(str(text or "").split())


def check_category(category: str) -> str:
    category = normalize(category).lower()
    if category not in CATEGORIES:
        raise ToolInputError(f"الفئة يجب أن تكون إحدى: {', '.join(CATEGORIES)}")
    return category


def code_mapping(table: Table, ctx: AgentContext) -> tuple[Mapping, str]:
    """Which field each column holds, by code alone (no model), in the extractor's order, and where that came from."""
    width = len(table.header)
    stored = ctx.layouts.get(fingerprint(table.header))
    if stored is not None and len(stored) == width:
        return list(stored), "stored_layout"
    by_titles = map_by_synonyms(table.header)
    if sufficient(by_titles):
        return by_titles, "synonyms"
    inferred = infer_mapping_by_arithmetic(table.header, table.rows) if table.rows else None
    if inferred is not None and sufficient(inferred):
        return list(inferred), "arithmetic"
    fuzzy = map_by_fuzzy_headers(table.header)
    if sufficient(fuzzy):
        return fuzzy, "fuzzy"
    return by_titles, "synonyms"


def _column_index(table: Table, raw_value: str) -> int | None:
    wanted = title_key(raw_value)
    return next((i for i, cell in enumerate(table.header) if title_key(cell) == wanted), None)


# ---------------------------------------------------------------------- reading
def lookup_mapping(ctx: AgentContext, category: str, raw_value: str, document_id: int | None = None) -> MemoryHit | None:
    category = check_category(category)
    raw = normalize(raw_value)
    if not raw:
        raise ToolInputError("القيمة المطلوب البحث عنها فارغة")
    if category == "value_mappings":
        return _lookup_value(ctx, raw)
    return _lookup_column(ctx, raw, document_id)


def _lookup_column(ctx: AgentContext, raw: str, document_id: int | None) -> MemoryHit | None:
    if document_id is not None:
        with ctx.db.session() as session:
            document = ctx.document(session, document_id)
            tables = ctx.tables(document)
        for table in tables:
            index = _column_index(table, raw)
            if index is None:
                continue
            stored = ctx.layouts.get(fingerprint(table.header))
            if stored is not None and len(stored) == len(table.header) and stored[index]:
                return MemoryHit(stored[index], "stored_layout", True, f"في تخطيط جدول المستند {document_id}")
    field = map_by_synonyms((raw,))[0]
    if field:
        return MemoryHit(field, "synonyms", True, "من مسميات الأعمدة المعروفة في النظام")
    guess = map_by_fuzzy_headers((raw,))[0]
    if guess:
        return MemoryHit(guess, "fuzzy", False, "تشابه تقريبي في الاسم فقط: يحتاج تأكيد المستخدم")
    return None


def _lookup_value(ctx: AgentContext, raw: str) -> MemoryHit | None:
    with ctx.db.session() as session:
        rows = session.execute(
            select(FeedbackLoop.original_value, FeedbackLoop.corrected_value, FeedbackLoop.field_name)
            .where(FeedbackLoop.verified.is_(True))
            .order_by(FeedbackLoop.correction_date.desc(), FeedbackLoop.id.desc())
        ).all()
    matches = [row for row in rows if normalize(row.original_value) == raw]
    if not matches:
        return None
    latest = matches[0]
    return MemoryHit(latest.corrected_value, "correction", True,
                     f"الحقل {latest.field_name}، صُحّحت {len(matches)} مرة")


# ---------------------------------------------------------------------- writing (only after the user approves)
def save_mapping(ctx: AgentContext, category: str, raw_value: str, canonical_value: str, document_id: int) -> str:
    category = check_category(category)
    raw, canonical = normalize(raw_value), normalize(canonical_value)
    if not raw or not canonical:
        raise ToolInputError("القيمة الأصلية والقيمة الصحيحة مطلوبتان")
    if category == "column_aliases":
        return _save_column(ctx, raw, canonical, document_id)
    return _save_value(ctx, raw, canonical, document_id)


def _save_column(ctx: AgentContext, raw: str, field: str, document_id: int) -> str:
    if field not in PAYROLL_FIELDS:
        raise ToolInputError(f"اسم الحقل يجب أن يكون أحد: {', '.join(PAYROLL_FIELDS)}")
    with ctx.db.session() as session:
        tables = ctx.tables(ctx.document(session, document_id))
    saved: set[str] = set()
    for table in tables:
        index = _column_index(table, raw)
        key = fingerprint(table.header)
        if index is None or key in saved:
            continue
        mapping, _source = code_mapping(table, ctx)
        mapping = [None if f == field else f for f in mapping]       # a field holds one column only
        mapping[index] = field
        ctx.layouts.put(key, mapping)
        saved.add(key)
    if not saved:
        raise ToolInputError(f"لا يوجد عمود بعنوان «{raw}» في جداول المستند {document_id}")
    return (f"حُفظ: العمود «{raw}» = {field} في {len(saved)} تخطيط جدول. يُستعمل عند استخراج أي ملف بنفس "
            "عناوين الأعمدة وترتيبها.")


def _save_value(ctx: AgentContext, raw: str, canonical: str, document_id: int) -> str:
    with ctx.db.session() as session:
        ctx.document(session, document_id)
        fields = session.scalars(select(ExtractedField).where(ExtractedField.document_id == document_id)).all()
        targets = [f for f in fields
                   if normalize(f.corrected_value if f.is_corrected else f.original_value) == raw]
        if not targets:
            raise ToolInputError(f"لا يوجد حقل قيمته «{raw}» في المستند {document_id}")
        try:
            for target in targets:
                apply_field_correction(session, ctx.learning, target, canonical,
                                       reason="تصحيح اعتمده المستخدم عبر الوكيل المحلي")
        except InvalidCorrection as exc:
            session.rollback()
            raise ToolInputError(f"القيمة «{canonical}» غير صالحة لهذا الحقل: {exc}") from exc
        session.commit()
        names = sorted({t.field_name for t in targets})
    return f"حُفظ: «{raw}» ← «{canonical}» في {len(targets)} حقل ({', '.join(names)}) من المستند {document_id}."
