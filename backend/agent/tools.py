"""The agent's tools. Every number, check and file comes from code: the model only chooses which tool to call and words
the answer. Documents are named by their id in the system (validated at upload), never by a path. National IDs are
masked before anything reaches the model. Writing to the learning store or exporting a file needs the user's approval in the run itself.

Each tool is a plain function over `AgentContext` (tested directly) wrapped by `@function_tool`.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from types import SimpleNamespace

from agents import RunContextWrapper, function_tool
from sqlalchemy import func, select

from agent.context import AgentContext, ToolInputError
from agent.memory import code_mapping, lookup_mapping, save_mapping
from core.schemas import AMOUNT_FIELDS, parse_amount
from database.models import Document, ExtractedField
from document_processing.exporter import ExportError, export_document
from services.corrections import payroll_warnings
from services.privacy import redact_national_ids

SAMPLE_ROWS = 5
MAX_TABLES_SHOWN = 3
MAX_CELL_CHARS = 40
MAX_WARNINGS_SHOWN = 10
MAX_DOCUMENTS_LISTED = 50


def _cell(text: str) -> str:
    text = redact_national_ids(" ".join(str(text).split()))
    return text if len(text) <= MAX_CELL_CHARS else text[:MAX_CELL_CHARS - 1] + "…"


def _row(cells) -> str:
    return " | ".join(_cell(c) for c in cells)


# ---------------------------------------------------------------------- plain functions
def list_documents(ctx: AgentContext, limit: int = 10) -> str:
    limit = max(1, min(int(limit), MAX_DOCUMENTS_LISTED))
    with ctx.db.session() as session:
        counts = dict(session.execute(
            select(ExtractedField.document_id, func.count()).group_by(ExtractedField.document_id)).all())
        documents = session.scalars(select(Document).order_by(Document.id.desc()).limit(limit)).all()
    if not documents:
        return "لا توجد مستندات مرفوعة بعد. ارفع الملف من واجهة النظام أولاً."
    lines = [f"#{d.id} | {_cell(d.filename)} | {d.file_type} | {d.status} | حقول: {counts.get(d.id, 0)}"
             for d in documents]
    return "المستندات (الأحدث أولاً):\n" + "\n".join(lines)


def inspect_document(ctx: AgentContext, document_id: int) -> str:
    with ctx.db.session() as session:
        document = ctx.document(session, document_id)
        tables = ctx.tables(document)
        head = f"المستند #{document.id}: {_cell(document.filename)} ({document.file_type}، الحالة {document.status})"
    if not tables:
        return head + "\nلا يحتوي جدولاً مقروءاً (مستند نصي): استعمل مسار الاستقبال في النظام."
    parts = [head, f"عدد الجداول: {len(tables)}"]
    for number, table in enumerate(tables[:MAX_TABLES_SHOWN], start=1):
        mapping, source = code_mapping(table, ctx)
        named = [f"{_cell(title)} → {field or '؟'}" for title, field in zip(table.header, mapping)]
        parts += [
            f"\nالجدول {number}: {len(table.rows)} صف، {len(table.header)} عمود",
            "الأعمدة: " + _row(table.header),
            f"ربط الأعمدة (المصدر: {source}): " + "، ".join(named),
            f"أول {min(SAMPLE_ROWS, len(table.rows))} صفوف:",
            *(_row(row) for row in table.rows[:SAMPLE_ROWS]),
        ]
    if len(tables) > MAX_TABLES_SHOWN:
        parts.append(f"\n… و{len(tables) - MAX_TABLES_SHOWN} جداول أخرى")
    return "\n".join(parts)


def check_memory(ctx: AgentContext, category: str, raw_value: str, document_id: int | None = None) -> str:
    hit = lookup_mapping(ctx, category, raw_value, document_id)
    if hit is None:
        return f"لا توجد قاعدة محفوظة لـ «{_cell(raw_value)}». اسأل المستخدم ولا تخمّن."
    state = "مؤكدة" if hit.confirmed else "غير مؤكدة (اسأل المستخدم قبل اعتمادها)"
    return f"«{_cell(raw_value)}» ← «{_cell(hit.canonical_value)}» ({state}؛ المصدر: {hit.source}؛ {hit.detail})"


def remember_correction(ctx: AgentContext, category: str, raw_value: str, canonical_value: str,
                        document_id: int) -> str:
    return save_mapping(ctx, category, raw_value, canonical_value, document_id)


def _effective_fields(ctx: AgentContext, document_id: int) -> tuple[Document, list]:
    with ctx.db.session() as session:
        document = ctx.document(session, document_id)
        fields = session.scalars(select(ExtractedField).where(ExtractedField.document_id == document_id)
                                 .order_by(ExtractedField.record_index, ExtractedField.id)).all()
    return document, fields


def run_payroll_check(ctx: AgentContext, document_id: int) -> str:
    document, fields = _effective_fields(ctx, document_id)
    if document.status != "completed":
        return f"المستند #{document_id} لم يكتمل استخراجه (الحالة: {document.status})."
    if not fields:
        return f"المستند #{document_id} ليس كشف رواتب (لا توجد حقول مستخرجة)."
    drafts = [SimpleNamespace(record_index=f.record_index, field_name=f.field_name,
                              value=f.corrected_value if f.is_corrected else f.original_value) for f in fields]
    warnings = payroll_warnings(drafts)
    totals: dict[str, float] = {name: 0.0 for name in AMOUNT_FIELDS}
    for d in drafts:
        if d.field_name in totals and d.value:
            try:
                totals[d.field_name] += parse_amount(d.value) or 0.0
            except ValueError:
                pass
    records = len({d.record_index for d in drafts})
    corrected = sum(1 for f in fields if f.is_corrected)
    lines = [
        f"فحص كشف الرواتب #{document_id} (بالكود، يشمل التصحيحات المعتمدة):",
        f"السجلات: {records}، الحقول المصححة: {corrected}",
        "المجاميع: " + "، ".join(f"{name} = {value:,.2f}" for name, value in totals.items()),
    ]
    if not warnings:
        lines.append("لا توجد تحذيرات: الحسابات متسقة ولا تكرار ولا قيم شاذة.")
        return "\n".join(lines)
    by_type = Counter(w.warning_type for w in warnings)
    lines.append("التحذيرات: " + "، ".join(f"{kind} × {count}" for kind, count in by_type.most_common()))
    for w in warnings[:MAX_WARNINGS_SHOWN]:
        where = f"السجل {w.record_index}" if w.record_index is not None else "الكشف"
        lines.append(f"- {where}: {w.warning_type}: {redact_national_ids(w.message)}")
    if len(warnings) > MAX_WARNINGS_SHOWN:
        lines.append(f"… و{len(warnings) - MAX_WARNINGS_SHOWN} تحذيرات أخرى")
    return "\n".join(lines)


def export_corrected_document(ctx: AgentContext, document_id: int) -> str:
    document, fields = _effective_fields(ctx, document_id)
    if document.status != "completed":
        raise ToolInputError(f"المستند #{document_id} لم يكتمل استخراجه (الحالة: {document.status})")
    try:
        result = export_document(ctx.stored_file(document), document.file_type, fields)
    except ExportError as exc:
        raise ToolInputError(f"تعذر التصدير: {exc}") from exc
    ctx.exports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    target = ctx.exports_dir / f"document-{document.id}_corrected_{stamp}.{result.extension}"
    target.write_bytes(result.data)
    note = f"، {len(result.unplaced)} تصحيح لم يُعثر على موضعه" if result.unplaced else ""
    return f"صُدّر ملف جديد (الأصل لم يُمس): {target}{note}"


# ---------------------------------------------------------------------- the tools the model sees
@function_tool
def list_documents_tool(ctx: RunContextWrapper[AgentContext], limit: int = 10) -> str:
    """List the documents uploaded to the system, newest first: id, file name, type, status, number of extracted fields.

    Args:
        limit: How many documents to list (1 to 50).
    """
    return list_documents(ctx.context, limit)


@function_tool
def inspect_document_tool(ctx: RunContextWrapper[AgentContext], document_id: int) -> str:
    """Describe a document's tables: column titles, which payroll field each column holds (by code), row counts and
    the first 5 rows. National IDs are masked.

    Args:
        document_id: The document's id in the system (from list_documents_tool).
    """
    return inspect_document(ctx.context, document_id)


@function_tool
def check_memory_tool(ctx: RunContextWrapper[AgentContext], category: str, raw_value: str,
                      document_id: int | None = None) -> str:
    """Look up a saved rule before guessing. Call it before naming any column or cleaning any value.

    Args:
        category: "column_aliases" (which payroll field a column title holds) or "value_mappings" (what a wrong
            value should read, from earlier approved corrections).
        raw_value: The column title or the value exactly as it appears in the document.
        document_id: For column_aliases, the document whose stored layout should be checked too.
    """
    return check_memory(ctx.context, category, raw_value, document_id)


@function_tool(needs_approval=True)
def remember_correction_tool(ctx: RunContextWrapper[AgentContext], category: str, raw_value: str,
                             canonical_value: str, document_id: int) -> str:
    """Save a correction or naming rule the user has just stated. The user approves it before it is written.

    Args:
        category: "column_aliases" (canonical_value is a payroll field name such as basic_salary, allowances,
            deductions, net_salary, employee_id, employee_name) or "value_mappings" (canonical_value is the right value).
        raw_value: The column title or the wrong value exactly as it appears in the document.
        canonical_value: The field name or the corrected value the user gave.
        document_id: The document the correction belongs to.
    """
    return remember_correction(ctx.context, category, raw_value, canonical_value, document_id)


@function_tool
def run_payroll_check_tool(ctx: RunContextWrapper[AgentContext], document_id: int) -> str:
    """Run the system's deterministic payroll checks on a document's extracted fields (approved corrections included):
    record count, totals, arithmetic discrepancies, duplicate IDs, negative net, outliers. Use it for every number.

    Args:
        document_id: The document's id in the system.
    """
    return run_payroll_check(ctx.context, document_id)


@function_tool(needs_approval=True)
def export_corrected_document_tool(ctx: RunContextWrapper[AgentContext], document_id: int) -> str:
    """Export a new copy of the document with every approved correction applied, in its own format (Excel stays
    Excel), into the system's exports folder. Only call this when the user explicitly asks to export. The user
    approves it before a file is written. The original file is never changed. Returns the new file's path.

    Args:
        document_id: The document's id in the system.
    """
    return export_corrected_document(ctx.context, document_id)


ALL_TOOLS = [list_documents_tool, inspect_document_tool, check_memory_tool, remember_correction_tool,
             run_payroll_check_tool, export_corrected_document_tool]
