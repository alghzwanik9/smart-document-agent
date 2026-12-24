"""Deterministic Payroll Cleaning Agent (Zero-LLM).

Reads a parsed payroll `Table` and its column mapping, normalizes every cell using explicit Python rules, flags every
problem row with Arabic explanations, and mathematically preserves EVERY input row:

    input_row_count == len(clean_rows) + len(issue_rows)

Each row index in `range(len(table.rows))` appears in EXACTLY ONE bucket (`clean_rows` or `issue_rows`). Originals are
never modified; exports write new UTF-8 CSV/XLSX files into `storage/exports/` with formula-injection protection and
national-ID redaction on issue reports by default.
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Sequence

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from core.schemas import AMOUNT_FIELDS, PAYROLL_FIELDS, PayrollRecord, format_amount, parse_amount
from document_processing.ocr import _BIDI_MARKS
from document_processing.table_extractor import (
    ARITHMETIC_TOLERANCE,
    Mapping,
    Table,
    _is_total,
    _key,
    _parse_number,
    check_arithmetic_discrepancy,
    check_duplicate_ids,
    check_salary_outliers,
)
from services.privacy import redact_national_ids

_ZERO_WIDTH = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad]")
_ARABIC_TO_ASCII = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")
_NULL_PLACEHOLDERS = frozenset({"-", "–", "—", "n/a", "na", "none", "null", "nil", "لا يوجد", "بدون", "فارغ"})
_NUMERIC_LITERAL_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_PERIOD_YM_RE = re.compile(r"^(\d{4})\s*[/\-]\s*(\d{1,2})$")
_PERIOD_MY_RE = re.compile(r"^(\d{1,2})\s*[/\-]\s*(\d{4})$")

# Explicit currency aliases only: never guess unknown suffixes.
CURRENCY_ALIASES: dict[str, str] = {
    "sar": "SAR", "sr": "SAR", "ر.س": "SAR", "ر.س.": "SAR", "رس": "SAR",
    "ريال": "SAR", "ريال سعودي": "SAR", "ریال": "SAR",
    "usd": "USD", "$": "USD", "دولار": "USD", "دولار امريكي": "USD", "دولار أمريكي": "USD",
    "eur": "EUR", "€": "EUR", "يورو": "EUR",
    "aed": "AED", "د.إ": "AED", "د.إ.": "AED", "درهم": "AED", "درهم اماراتي": "AED",
    "egp": "EGP", "ج.م": "EGP", "ج.م.": "EGP", "جنيه": "EGP", "جنيه مصري": "EGP",
    "kwd": "KWD", "د.ك": "KWD", "د.ك.": "KWD", "دينار": "KWD",
    "qar": "QAR", "ر.ق": "QAR", "ر.ق.": "QAR",
    "bhd": "BHD", "د.ب": "BHD", "د.ب.": "BHD",
    "omr": "OMR", "ر.ع": "OMR", "ر.ع.": "OMR",
}

_CURRENCY_KEYS = sorted(CURRENCY_ALIASES.keys(), key=len, reverse=True)
_CURRENCY_ALT = "|".join(re.escape(k) for k in _CURRENCY_KEYS)
_COMPOUND_AMOUNT_TRAILING_RE = re.compile(rf"^(.+?)\s*({_CURRENCY_ALT})\s*$", re.IGNORECASE)
_COMPOUND_AMOUNT_LEADING_RE = re.compile(rf"^\s*({_CURRENCY_ALT})\s*(.+)$", re.IGNORECASE)

# Safe compound employee cell patterns (only when employee_id column is empty/unmapped).
_ID_TOKEN = r"[A-Za-z]{1,6}[-_]?\d{2,10}"
_COMPOUND_EMP_LEAD_ID_RE = re.compile(rf"^({_ID_TOKEN})\s*[-–—|/:]\s*(.+)$")
_COMPOUND_EMP_TRAIL_PAREN_RE = re.compile(rf"^(.+?)\s*[(\[]\s*({_ID_TOKEN})\s*[)\]]\s*$")
_COMPOUND_EMP_TRAIL_DASH_RE = re.compile(rf"^(.+?)\s*[-–—|/:]\s*({_ID_TOKEN})\s*$")

ISSUE_LABELS_AR: dict[str, str] = {
    "blank_row": "صف فارغ",
    "repeated_header": "تكرار سطر العناوين",
    "total_row": "صف إجمالي/مجموع",
    "missing_identity": "غياب اسم الموظف ورقمه الوظيفي",
    "missing_amount": "لا يوجد أي مبلغ مالي صالح في الصف",
    "unparseable_amount": "قيمة مالية غير قابلة للقراءة",
    "arithmetic_discrepancy": "فرق حسابي بين (الأساسي + البدلات - الاستقطاعات) والصافي",
    "negative_net_salary": "راتب صافي سالب",
    "non_positive_basic_salary": "راتب أساسي غير موجب",
    "duplicate_employee_id": "تكرار الرقم الوظيفي داخل الكشف",
    "salary_outlier": "قيمة شاذة في الراتب الصافي (تتجاوز 3 انحرافات معيارية)",
    "invalid_record": "سجل غير صالح وفق مخطط الرواتب",
}

FIELD_LABELS_AR: dict[str, str] = {
    "employee_id": "الرقم الوظيفي",
    "employee_name": "اسم الموظف",
    "period": "الفترة",
    "basic_salary": "الراتب الأساسي",
    "allowances": "البدلات",
    "deductions": "الاستقطاعات",
    "net_salary": "صافي الراتب",
    "currency": "العملة",
}

IssueSeverity = Literal["error", "warning", "filtered"]


@dataclass(frozen=True)
class IssueItem:
    row_index: int
    reason_code: str
    field_name: str | None
    raw_value: str
    detail_ar: str
    severity: IssueSeverity = "error"


@dataclass(frozen=True)
class CleanRow:
    row_index: int
    record: dict[str, str | float | None]
    transformations: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class IssueRow:
    row_index: int
    raw_cells: tuple[str, ...]
    issues: list[IssueItem]
    partial_record: dict[str, str | float | None] = field(default_factory=dict)


@dataclass(frozen=True)
class CleaningResult:
    header: tuple[str, ...]
    mapping: list[str | None]
    mapping_source: str
    input_row_count: int
    clean_rows: list[CleanRow]
    issue_rows: list[IssueRow]
    issues: list[IssueItem]
    transformations_applied: dict[str, int]
    totals: dict[str, float]


# ---------------------------------------------------------------------- normalization primitives
def normalize_text(raw: Any) -> tuple[str, list[str]]:
    """Strips invisible bidi/zero-width marks, NFKC-normalizes presentation forms, and collapses whitespace."""
    if raw is None:
        return "", []
    original = str(raw)
    transforms: list[str] = []
    cleaned = _BIDI_MARKS.sub("", original)
    cleaned = _ZERO_WIDTH.sub("", cleaned)
    if cleaned != original:
        transforms.append("stripped_bidi_marks")
    nfkc = unicodedata.normalize("NFKC", cleaned)
    if nfkc != cleaned:
        transforms.append("nfkc_normalized")
    collapsed = " ".join(nfkc.split())
    if collapsed != nfkc and original.strip() != collapsed:
        transforms.append("collapsed_whitespace")
    return collapsed, transforms


def normalize_digits(text: str) -> tuple[str, bool]:
    converted = text.translate(_ARABIC_TO_ASCII)
    return converted, converted != text


def normalize_currency(raw: str) -> str | None:
    key = raw.strip().casefold().rstrip()
    if key in CURRENCY_ALIASES:
        return CURRENCY_ALIASES[key]
    collapsed = " ".join(key.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").split())
    return CURRENCY_ALIASES.get(collapsed)


def normalize_period(raw: str) -> tuple[str, bool]:
    ascii_text, changed = normalize_digits(raw)
    m_ym = _PERIOD_YM_RE.match(ascii_text)
    if m_ym:
        year, month = int(m_ym.group(1)), int(m_ym.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}", True
    m_my = _PERIOD_MY_RE.match(ascii_text)
    if m_my:
        month, year = int(m_my.group(1)), int(m_my.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}", True
    return ascii_text, changed


def parse_clean_amount(raw: str) -> tuple[float | None, str | None, list[str], bool]:
    """Parses a payroll amount cell cleanly.

    Returns `(amount, detected_currency, transformations, failed)`.
    - Blank or explicit placeholder (`-`, `n/a`, `لا يوجد`) -> `(None, None, [], False)`.
    - Known currency prefix/suffix is stripped and returned separately.
    - Anything else non-numeric -> `(None, None, [], True)` so it is logged in `issues`.
    """
    text, transforms = normalize_text(raw)
    if not text or text.casefold() in _NULL_PLACEHOLDERS:
        return None, None, transforms, False

    ascii_text, digits_changed = normalize_digits(text)
    if digits_changed:
        transforms.append("normalized_digits")

    detected_currency: str | None = None
    amount: float | None = None
    candidate = ascii_text

    # Check explicit known currency prefix/suffix BEFORE `_parse_number` (which silently strips currencies).
    m_trail = _COMPOUND_AMOUNT_TRAILING_RE.match(ascii_text)
    m_lead = None if m_trail else _COMPOUND_AMOUNT_LEADING_RE.match(ascii_text)
    match = m_trail or m_lead
    if match:
        if m_trail:
            num_part, cur_part = match.group(1).strip(), match.group(2).strip()
        else:
            cur_part, num_part = match.group(1).strip(), match.group(2).strip()
        cur = normalize_currency(cur_part)
        if cur is not None:
            parsed = _parse_number(num_part)
            if parsed is not None:
                amount = parsed
                detected_currency = cur
                transforms.append(f"split_currency:{cur}")

    # Direct numeric parse (handles commas, spaces, parentheses, trailing minus).
    if amount is None:
        amount = _parse_number(ascii_text)

    if amount is None:
        try:
            amount = parse_amount(candidate)
        except ValueError:
            amount = None

    if amount is None:
        return None, None, transforms, True

    # Guard against NaN / Inf strings passing float().
    if not (amount == amount and abs(amount) != float("inf")):
        return None, None, transforms, True

    return round(float(amount), 4), detected_currency, transforms, False


def split_compound_employee(name_text: str) -> tuple[str, str] | None:
    """Safely splits `'EMP-001 - أحمد علي'` or `'أحمد علي (EMP-001)'` when an explicit ID token exists."""
    for regex, id_first in (
        (_COMPOUND_EMP_LEAD_ID_RE, True),
        (_COMPOUND_EMP_TRAIL_PAREN_RE, False),
        (_COMPOUND_EMP_TRAIL_DASH_RE, False),
    ):
        match = regex.match(name_text.strip())
        if match:
            if id_first:
                emp_id, emp_name = match.group(1).strip(), match.group(2).strip()
            else:
                emp_name, emp_id = match.group(1).strip(), match.group(2).strip()
            if emp_name and emp_id:
                return emp_name, emp_id
    return None


def compute_totals(clean_rows: Sequence[CleanRow]) -> dict[str, float]:
    """Deterministic Python sums strictly over clean rows."""
    totals = {field_name: 0.0 for field_name in AMOUNT_FIELDS}
    for row in clean_rows:
        for field_name in AMOUNT_FIELDS:
            val = row.record.get(field_name)
            if isinstance(val, (int, float)):
                totals[field_name] += float(val)
    return {k: round(v, 2) for k, v in totals.items()}


def _csv_safe(value: Any) -> Any:
    """Prevents CSV/Excel formula injection on untrusted text cells while preserving plain numeric values."""
    if value is None or isinstance(value, (int, float)):
        return value
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r") and not _NUMERIC_LITERAL_RE.match(text):
        return "'" + text
    return text


def _safe_text(value: str, redact_pii: bool) -> str:
    return redact_national_ids(value) if redact_pii else value


# ---------------------------------------------------------------------- core cleaning pipeline
def clean_table(
    table: Table,
    mapping: Mapping,
    mapping_source: str = "code",
    *,
    check_outliers: bool = True,
    tolerance: float = ARITHMETIC_TOLERANCE,
) -> CleaningResult:
    """Cleans a payroll `Table` deterministically with exact row conservation."""
    if len(mapping) != len(table.header):
        raise ValueError(f"Mapping width ({len(mapping)}) does not match header width ({len(table.header)})")

    header_keys = [_key(cell) for cell in table.header]
    row_issues: dict[int, list[IssueItem]] = {}
    candidates: list[tuple[int, dict[str, str | float | None], list[str], PayrollRecord]] = []
    partial_records: dict[int, dict[str, str | float | None]] = {}
    transform_counts: Counter[str] = Counter()

    def add_issue(row_idx: int, reason_code: str, field_name: str | None, raw_val: str,
                  detail_ar: str | None = None, severity: IssueSeverity = "error") -> None:
        msg = detail_ar or ISSUE_LABELS_AR.get(reason_code, reason_code)
        row_issues.setdefault(row_idx, []).append(
            IssueItem(
                row_index=row_idx,
                reason_code=reason_code,
                field_name=field_name,
                raw_value=redact_national_ids(str(raw_val)),
                detail_ar=redact_national_ids(msg),
                severity=severity,
            )
        )

    for row_idx, raw_row in enumerate(table.rows):
        normalized_cells = [normalize_text(c)[0] for c in raw_row]

        # 1. Completely blank row
        if not any(normalized_cells):
            add_issue(row_idx, "blank_row", None, "", severity="filtered")
            continue

        # 2. Repeated header row
        padded_keys = [_key(c) for c in normalized_cells]
        if padded_keys[:len(header_keys)] == header_keys and len(padded_keys) >= len(header_keys):
            add_issue(row_idx, "repeated_header", None, " | ".join(normalized_cells[:4]), severity="filtered")
            continue

        # 3. Total / summary row check (first non-empty cell or mapped identity cell)
        first_non_empty = next((c for c in normalized_cells if c), "")
        if _is_total(first_non_empty):
            add_issue(row_idx, "total_row", None, first_non_empty, severity="filtered")
            continue

        record: dict[str, str | float | None] = {f: None for f in PAYROLL_FIELDS}
        row_transforms: list[str] = []
        detected_currency: str | None = None

        for col_idx, field_name in enumerate(mapping):
            if field_name is None or col_idx >= len(raw_row):
                continue
            raw_cell = str(raw_row[col_idx])

            if field_name in AMOUNT_FIELDS:
                amount, cur, transforms, failed = parse_clean_amount(raw_cell)
                row_transforms.extend(transforms)
                if cur and detected_currency is None:
                    detected_currency = cur
                if failed:
                    add_issue(
                        row_idx,
                        "unparseable_amount",
                        field_name,
                        raw_cell,
                        f"تعذر قراءة مبلغ في حقل {FIELD_LABELS_AR.get(field_name, field_name)}.",
                        severity="error",
                    )
                elif amount is not None:
                    record[field_name] = amount
            else:
                cleaned, transforms = normalize_text(raw_cell)
                row_transforms.extend(transforms)
                if not cleaned or cleaned.casefold() in _NULL_PLACEHOLDERS:
                    continue
                if field_name == "employee_id":
                    cleaned_id, changed = normalize_digits(cleaned)
                    if changed:
                        row_transforms.append("normalized_digits")
                    record[field_name] = cleaned_id
                elif field_name == "period":
                    cleaned_period, changed = normalize_period(cleaned)
                    if changed:
                        row_transforms.append("normalized_period")
                    record[field_name] = cleaned_period
                elif field_name == "currency":
                    cur = normalize_currency(cleaned)
                    if cur is not None:
                        if cur != cleaned:
                            row_transforms.append(f"normalized_currency:{cur}")
                        record[field_name] = cur
                    else:
                        record[field_name] = cleaned.upper()
                else:
                    record[field_name] = cleaned

        if detected_currency and not record.get("currency"):
            record["currency"] = detected_currency
            row_transforms.append(f"inferred_currency:{detected_currency}")

        # Safe compound employee cell splitting (only when employee_id is still missing)
        if not record.get("employee_id") and isinstance(record.get("employee_name"), str):
            split = split_compound_employee(record["employee_name"])
            if split is not None:
                record["employee_name"], record["employee_id"] = split
                row_transforms.append("split_compound_id")

        partial_records[row_idx] = dict(record)

        identity = str(record.get("employee_name") or record.get("employee_id") or "")
        if identity and not identity.startswith("=") and _is_total(identity):
            add_issue(row_idx, "total_row", "employee_name", identity, severity="filtered")
            continue

        for t in row_transforms:
            transform_counts[t] += 1

        if not identity:
            add_issue(row_idx, "missing_identity", "employee_name", " | ".join(normalized_cells[:3]), severity="error")

        if not any(isinstance(record.get(f), (int, float)) for f in AMOUNT_FIELDS):
            add_issue(row_idx, "missing_amount", "net_salary", " | ".join(normalized_cells[:4]), severity="error")

        # Validate schema and row-level arithmetic/logical rules if we have at least identity or amount
        if row_idx not in row_issues:
            try:
                pr = PayrollRecord(**{k: v for k, v in record.items() if v is not None})
            except Exception:
                add_issue(row_idx, "invalid_record", None, " | ".join(normalized_cells[:4]), severity="error")
                continue

            arith_warn = check_arithmetic_discrepancy(pr, row_idx, threshold=tolerance)
            if arith_warn is not None:
                add_issue(
                    row_idx,
                    arith_warn.warning_type,
                    arith_warn.field_name,
                    format_amount(pr.net_salary) if pr.net_salary is not None else "",
                    f"فرق حسابي: المتوقع {arith_warn.details.get('expected'):.2f} "
                    f"والفعلي {arith_warn.details.get('actual'):.2f} "
                    f"(الفرق {arith_warn.details.get('discrepancy'):.2f}).",
                    severity="error",
                )
            if pr.net_salary is not None and pr.net_salary < 0:
                add_issue(
                    row_idx,
                    "negative_net_salary",
                    "net_salary",
                    format_amount(pr.net_salary),
                    f"راتب صافي سالب ({pr.net_salary:.2f}).",
                    severity="error",
                )
            if pr.basic_salary is not None and pr.basic_salary <= 0:
                add_issue(
                    row_idx,
                    "non_positive_basic_salary",
                    "basic_salary",
                    format_amount(pr.basic_salary),
                    f"راتب أساسي غير موجب ({pr.basic_salary:.2f}).",
                    severity="error",
                )
            candidates.append((row_idx, record, row_transforms, pr))

    # Batch-level duplicate IDs and 3-sigma outliers over rows that passed row-level parsing
    if candidates:
        batch_records = [c[3] for c in candidates]
        for warn in check_duplicate_ids(batch_records):
            if warn.record_index is None:
                continue
            orig_row_idx = candidates[warn.record_index][0]
            emp_id = str(warn.details.get("employee_id", ""))
            add_issue(
                orig_row_idx,
                "duplicate_employee_id",
                "employee_id",
                emp_id,
                f"تكرار الرقم الوظيفي «{emp_id}» داخل الكشف.",
                severity="error",
            )
        if check_outliers:
            for warn in check_salary_outliers(batch_records):
                if warn.warning_type != "salary_outlier" or warn.record_index is None:
                    continue
                orig_row_idx = candidates[warn.record_index][0]
                val = warn.details.get("value")
                z = warn.details.get("z_score")
                add_issue(
                    orig_row_idx,
                    "salary_outlier",
                    "net_salary",
                    str(val),
                    f"قيمة شاذة في الراتب الصافي ({val}، z-score = {z}).",
                    severity="warning",
                )

    # Exact row partition: every row_index appears in EITHER clean_rows OR issue_rows.
    clean_rows: list[CleanRow] = []
    issue_rows: list[IssueRow] = []
    all_issues: list[IssueItem] = []

    candidate_by_idx = {row_idx: (record, transforms) for row_idx, record, transforms, _ in candidates}
    for row_idx, raw_row in enumerate(table.rows):
        if row_idx in row_issues:
            items = row_issues[row_idx]
            issue_rows.append(
                IssueRow(
                    row_index=row_idx,
                    raw_cells=tuple(str(c) for c in raw_row),
                    issues=items,
                    partial_record=partial_records.get(row_idx, {}),
                )
            )
            all_issues.extend(items)
        else:
            record, transforms = candidate_by_idx[row_idx]
            clean_rows.append(CleanRow(row_index=row_idx, record=record, transformations=transforms))

    totals = compute_totals(clean_rows)
    return CleaningResult(
        header=tuple(table.header),
        mapping=list(mapping),
        mapping_source=mapping_source,
        input_row_count=len(table.rows),
        clean_rows=clean_rows,
        issue_rows=issue_rows,
        issues=all_issues,
        transformations_applied=dict(sorted(transform_counts.items())),
        totals=totals,
    )


# ---------------------------------------------------------------------- CSV / XLSX exports
def render_clean_csv(result: CleaningResult, *, redact_pii: bool = False) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["رقم_الصف", *[FIELD_LABELS_AR[f] for f in PAYROLL_FIELDS]])
    for row in result.clean_rows:
        out: list[Any] = [row.row_index + 1]
        for f in PAYROLL_FIELDS:
            val = row.record.get(f)
            if isinstance(val, str):
                val = _safe_text(val, redact_pii)
            out.append(_csv_safe("" if val is None else val))
        writer.writerow(out)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def render_issues_csv(result: CleaningResult, *, redact_pii: bool = True) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["رقم_الصف", "درجة_الملاحظة", "الرمز", "الحقل", "القيمة", "الوصف"])
    for item in result.issues:
        writer.writerow([
            item.row_index + 1,
            item.severity,
            item.reason_code,
            FIELD_LABELS_AR.get(item.field_name, item.field_name or "") if item.field_name else "",
            _csv_safe(_safe_text(item.raw_value, redact_pii)),
            _csv_safe(_safe_text(item.detail_ar, redact_pii)),
        ])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def render_clean_and_issues_xlsx(result: CleaningResult, *, redact_pii: bool = True) -> bytes:
    wb = Workbook()
    header_fill = PatternFill(start_color="4A90E2", end_color="4A90E2", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")

    def style_header(ws) -> None:
        ws.views.sheetView[0].rightToLeft = True
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font

    # Sheet 1: Clean rows
    ws_clean = wb.active
    ws_clean.title = "البيانات_النظيفة"
    ws_clean.append(["رقم_الصف", *[FIELD_LABELS_AR[f] for f in PAYROLL_FIELDS]])
    style_header(ws_clean)
    for row in result.clean_rows:
        values: list[Any] = [row.row_index + 1]
        for f in PAYROLL_FIELDS:
            val = row.record.get(f)
            if isinstance(val, (int, float)):
                values.append(val)
            else:
                values.append(_csv_safe(_safe_text(str(val), redact_pii)) if val is not None else "")
        ws_clean.append(values)

    # Sheet 2: Issues
    ws_issues = wb.create_sheet("الملاحظات_issues")
    ws_issues.append(["رقم_الصف", "درجة_الملاحظة", "الرمز", "الحقل", "القيمة", "الوصف"])
    style_header(ws_issues)
    for item in result.issues:
        ws_issues.append([
            item.row_index + 1,
            item.severity,
            item.reason_code,
            FIELD_LABELS_AR.get(item.field_name, item.field_name or "") if item.field_name else "",
            _csv_safe(_safe_text(item.raw_value, redact_pii)),
            _csv_safe(_safe_text(item.detail_ar, redact_pii)),
        ])

    # Sheet 3: Reconciliation summary
    ws_sum = wb.create_sheet("ملخص_الجودة")
    ws_sum.append(["المؤشر", "القيمة"])
    style_header(ws_sum)
    ws_sum.append(["عدد صفوف الإدخال", result.input_row_count])
    ws_sum.append(["عدد الصفوف النظيفة", len(result.clean_rows)])
    ws_sum.append(["عدد صفوف الملاحظات (issues)", len(result.issue_rows)])
    ws_sum.append([
        "معادلة حفظ الصفوف",
        "سليم" if result.input_row_count == len(result.clean_rows) + len(result.issue_rows) else "خلل",
    ])
    for field_name, total in result.totals.items():
        ws_sum.append([f"مجموع {FIELD_LABELS_AR.get(field_name, field_name)}", total])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def write_cleaning_exports(
    result: CleaningResult,
    exports_dir: Path,
    document_id: int | str,
    *,
    fmt: Literal["csv", "xlsx"] = "xlsx",
    redact_issues_pii: bool = True,
) -> dict[str, Path]:
    """Writes new clean/issues export files inside `exports_dir` (never modifies originals)."""
    exports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    if fmt == "csv":
        clean_path = exports_dir / f"document-{document_id}_clean_{stamp}.csv"
        issues_path = exports_dir / f"document-{document_id}_issues_{stamp}.csv"
        clean_path.write_bytes(render_clean_csv(result))
        issues_path.write_bytes(render_issues_csv(result, redact_pii=redact_issues_pii))
        return {"clean": clean_path, "issues": issues_path}
    if fmt == "xlsx":
        bundle_path = exports_dir / f"document-{document_id}_cleaned_bundle_{stamp}.xlsx"
        bundle_path.write_bytes(render_clean_and_issues_xlsx(result, redact_pii=redact_issues_pii))
        return {"bundle": bundle_path}
    raise ValueError(f"Unsupported cleaning export format: {fmt!r}")
