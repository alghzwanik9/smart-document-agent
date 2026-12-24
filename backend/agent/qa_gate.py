"""Deterministic QA Gate for the Payroll Agent team.

Nothing leaves the pipeline or enters persistent memory without passing pure-Python checks:
1. Row conservation: `input_row_count == len(clean_rows) + len(issue_rows)` with exact disjoint index coverage.
2. Arithmetic integrity: every total matches an independent Python recomputation from `clean_rows`.
3. Zero-PII guard: no national IDs appear in memory entries, LLM-facing text, or shared reports.
4. Citation grounding: every case id mentioned in a report belongs to retrieved precedents (or the case itself).
5. Human approval: any proposed column/value rule requires explicit approval before saving.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Sequence

from agent.cleaning import CleaningResult, compute_totals
from services.privacy import looks_like_national_id

_CASE_ID_RE = re.compile(r"(?<![A-Z0-9])[A-Z]{3}-\d{4}-\d+(?!\d)")
TOTAL_TOLERANCE = 0.05


@dataclass(frozen=True)
class QACheck:
    name: str
    passed: bool
    detail_ar: str
    severity: Literal["blocker", "warning"] = "blocker"


@dataclass(frozen=True)
class QAGateResult:
    passed: bool
    checks: list[QACheck] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    requires_human_approval: bool = False


def check_row_conservation(result: CleaningResult) -> QACheck:
    clean_ids = [r.row_index for r in result.clean_rows]
    issue_ids = [r.row_index for r in result.issue_rows]
    clean_set = set(clean_ids)
    issue_set = set(issue_ids)
    expected = set(range(result.input_row_count))

    dup_clean = len(clean_ids) != len(clean_set)
    dup_issue = len(issue_ids) != len(issue_set)
    overlap = clean_set & issue_set
    missing = expected - (clean_set | issue_set)
    extra = (clean_set | issue_set) - expected
    count_ok = (len(clean_ids) + len(issue_ids)) == result.input_row_count

    ok = count_ok and not dup_clean and not dup_issue and not overlap and not missing and not extra
    if ok:
        return QACheck(
            name="row_conservation",
            passed=True,
            detail_ar=f"حفظ الصفوف سليم: {result.input_row_count} = {len(clean_ids)} نظيف + {len(issue_ids)} ملاحظات.",
        )
    return QACheck(
        name="row_conservation",
        passed=False,
        detail_ar=(
            f"خلل في حفظ الصفوف: الإدخال={result.input_row_count}، النظيف={len(clean_ids)}، "
            f"الملاحظات={len(issue_ids)}، تداخل={len(overlap)}، مفقود={len(missing)}، زائد={len(extra)}."
        ),
    )


def check_totals_integrity(result: CleaningResult, claimed_totals: Mapping[str, float] | None = None) -> QACheck:
    recomputed = compute_totals(result.clean_rows)
    for field_name, expected in recomputed.items():
        actual = float(result.totals.get(field_name, 0.0))
        if abs(expected - actual) > 1e-6:
            return QACheck(
                name="totals_integrity",
                passed=False,
                detail_ar=f"مجموع {field_name} المخزّن ({actual:.2f}) لا يطابق إعادة الحساب بالكود ({expected:.2f}).",
            )
    if claimed_totals is not None:
        for field_name, claimed in claimed_totals.items():
            if field_name not in recomputed:
                return QACheck(
                    name="totals_integrity",
                    passed=False,
                    detail_ar=f"مجموع غير معروف في التقرير: {field_name}.",
                )
            if abs(float(claimed) - recomputed[field_name]) > TOTAL_TOLERANCE:
                return QACheck(
                    name="totals_integrity",
                    passed=False,
                    detail_ar=(
                        f"رقم غير مطابق في المخرجات لحقل {field_name}: "
                        f"المذكور {float(claimed):.2f} والمحسوب بالكود {recomputed[field_name]:.2f}."
                    ),
                )
    return QACheck(
        name="totals_integrity",
        passed=True,
        detail_ar="كل المجاميع محسوبة ومتحققة بالكود فقط.",
    )


def check_no_pii(texts: Sequence[str], *, check_name: str = "no_pii_leakage") -> QACheck:
    for text in texts:
        if text and looks_like_national_id(text):
            return QACheck(
                name=check_name,
                passed=False,
                detail_ar="تم اكتشاف رقم يشبه الهوية الوطنية داخل مخرجات أو ذاكرة يُمنع وجودها فيها.",
            )
    return QACheck(
        name=check_name,
        passed=True,
        detail_ar="لا توجد أرقام هوية وطنية صريحة في المخرجات أو الذاكرة المفحوصة.",
    )


def verify_memory_entry_safe(raw_value: str, canonical_value: str) -> QACheck:
    return check_no_pii([raw_value, canonical_value], check_name="memory_no_pii")


def check_citations(
    report_text: str | None = None,
    cited_case_ids: Sequence[str] | None = None,
    allowed_case_ids: Sequence[str] = (),
) -> QACheck:
    allowed = set(allowed_case_ids)
    invalid: set[str] = set()
    for cid in (cited_case_ids or ()):
        if cid not in allowed:
            invalid.add(cid)
    if report_text:
        for found in _CASE_ID_RE.findall(report_text):
            if found not in allowed:
                invalid.add(found)
    if invalid:
        return QACheck(
            name="citations_grounded",
            passed=False,
            detail_ar=f"استشهادات غير مستندة إلى سوابق مسترجعة: {', '.join(sorted(invalid))}.",
        )
    return QACheck(
        name="citations_grounded",
        passed=True,
        detail_ar="كل معرّفات القضايا المستشهد بها موثَّقة أو لا توجد استشهادات.",
    )


def evaluate_qa_gate(
    cleaning_result: CleaningResult,
    *,
    report_text: str | None = None,
    cited_case_ids: Sequence[str] | None = None,
    allowed_case_ids: Sequence[str] = (),
    claimed_totals: Mapping[str, float] | None = None,
    memory_entries: Sequence[Any] = (),
    proposed_rules: Sequence[Any] = (),
    rules_persisted: bool = False,
    rules_approved: bool = False,
) -> QAGateResult:
    """Runs all deterministic QA checks and returns a single pass/fail verdict."""
    checks: list[QACheck] = [
        check_row_conservation(cleaning_result),
        check_totals_integrity(cleaning_result, claimed_totals=claimed_totals),
    ]

    pii_targets: list[str] = []
    if report_text:
        pii_targets.append(report_text)
    for entry in memory_entries:
        pii_targets.append(str(entry))
    checks.append(check_no_pii(pii_targets))

    if report_text is not None or cited_case_ids is not None:
        checks.append(check_citations(report_text, cited_case_ids, allowed_case_ids))

    requires_approval = bool(proposed_rules)
    if rules_persisted and not rules_approved:
        checks.append(
            QACheck(
                name="human_approval_required",
                passed=False,
                detail_ar="ممنوع حفظ قاعدة أو تصحيح دائم في الذاكرة دون موافقة بشرية صريحة.",
            )
        )
    elif requires_approval and not rules_approved:
        checks.append(
            QACheck(
                name="human_approval_required",
                passed=True,
                detail_ar=f"توجد {len(proposed_rules)} قاعدة مقترحة بانتظار موافقة المحاسب قبل الحفظ.",
                severity="warning",
            )
        )
    else:
        checks.append(
            QACheck(
                name="human_approval_required",
                passed=True,
                detail_ar="لا توجد قواعد محفوظة بدون موافقة بشرية.",
            )
        )

    blockers = [c.detail_ar for c in checks if not c.passed and c.severity == "blocker"]
    warnings = [c.detail_ar for c in checks if c.severity == "warning"]
    return QAGateResult(
        passed=not blockers,
        checks=checks,
        blockers=blockers,
        warnings=warnings,
        requires_human_approval=requires_approval and not rules_approved,
    )
