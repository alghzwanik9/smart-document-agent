"""Specialized Payroll Sub-Agent Team & deterministic Supervisor/Router (Step 12 Phase B).

Zero-LLM first: every stage (Intake, Cleaning, Audit, QA Gate, Reporting, Routing) runs deterministically in Python so
low-spec air-gapped government laptops get 100% accurate arithmetic, row conservation and `issues` reports with NO LLM.
When a local Ollama model is available and permitted by `hardware_probe`, `build_payroll_team_agent` exposes the same
verified functions as tools with `needs_approval=True` on every write/export action.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from agents import Agent, RunContextWrapper, function_tool

from agent.cleaning import (
    FIELD_LABELS_AR,
    ISSUE_LABELS_AR,
    CleaningResult,
    clean_table,
    write_cleaning_exports,
)
from agent.config import build_local_model
from agent.context import AgentContext, ToolInputError
from agent.hardware_probe import TierRecommendation, resolve_runtime_tier
from agent.memory import code_mapping
from agent.qa_gate import QAGateResult, evaluate_qa_gate
from core.schemas import AMOUNT_FIELDS
from document_processing.table_extractor import Table, sufficient
from services.privacy import redact_national_ids

StageName = Literal["intake", "cleaning", "audit", "compare", "qa", "reporting"]


@dataclass(frozen=True)
class ProposedRule:
    """A column-mapping suggestion that needs explicit accountant approval before saving."""

    table_number: int
    raw_column: str
    suggested_field: str | None
    source: str
    reason_ar: str


@dataclass(frozen=True)
class IntakeTableResult:
    table_number: int
    table: Table
    mapping: list[str | None]
    mapping_source: str
    is_payroll: bool
    proposed_rules: list[ProposedRule] = field(default_factory=list)


@dataclass(frozen=True)
class AuditSummary:
    input_row_count: int
    clean_row_count: int
    issue_row_count: int
    issue_counts_by_code: dict[str, int]
    issue_counts_by_severity: dict[str, int]
    totals: dict[str, float]
    discrepancy_count: int
    duplicate_id_count: int
    outlier_count: int


@dataclass(frozen=True)
class ComparisonSummary:
    previous_doc_id: int | None
    current_doc_id: int | None
    matched_employees: int
    added_employees: int
    removed_employees: int
    changed_net_count: int
    previous_net_total: float
    current_net_total: float
    net_delta: float
    net_delta_pct: float | None
    top_changes: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class PayrollPipelineReport:
    document_id: int
    filename: str
    tier: TierRecommendation | None
    intake_tables: list[IntakeTableResult]
    cleaning_results: list[CleaningResult]
    audit: AuditSummary
    comparison: ComparisonSummary | None
    qa_results: list[QAGateResult]
    qa_passed: bool
    proposed_rules: list[ProposedRule]
    report_ar: str
    exported_files: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------- deterministic Supervisor / Router
_INTENT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("compare", ("قارن", "مقارنة", "مقابل", "عن الشهر", "compare", "diff", "vs")),
    ("cleaning", ("نظف", "نظّف", "تنظيف", "وحد", "وحّد", "توحيد", "ملاحظات", "issues", "clean", "normalize")),
    ("audit", ("دقق", "دقّق", "تدقيق", "افحص", "فحص", "تحقق", "مجموع", "شاذ", "فرق", "audit", "check", "verify")),
    ("intake", ("اعمدة", "أعمدة", "استقبل", "اقرأ", "تصفح", "تفاصيل", "inspect", "headers", "columns")),
    ("reporting", ("تقرير", "ملخص", "لخص", "لخّص", "مسودة", "report", "summary", "draft")),
)


def route_intent(prompt: str) -> list[StageName]:
    """Deterministically routes an accountant request to the required sub-agent stages (no LLM)."""
    text = " ".join((prompt or "").casefold().split())
    matched: set[str] = set()
    for stage, keywords in _INTENT_KEYWORDS:
        if any(k in text for k in keywords):
            matched.add(stage)

    if not matched:
        return ["intake", "cleaning", "audit", "qa", "reporting"]

    stages: list[StageName] = ["intake"]
    if matched & {"cleaning", "audit", "compare", "reporting"}:
        stages.append("cleaning")
    if matched & {"audit", "compare", "reporting"}:
        stages.append("audit")
    if "compare" in matched:
        stages.append("compare")
    if "cleaning" in stages:
        stages.append("qa")
    if matched & {"reporting", "cleaning", "audit", "compare"}:
        stages.append("reporting")
    return stages


# ---------------------------------------------------------------------- Sub-Agent 1: Intake
def run_intake_subagent(ctx: AgentContext, document_id: int) -> tuple[str, list[IntakeTableResult]]:
    """Reads all tables in a document by id and maps columns by code (never auto-saves fuzzy guesses)."""
    with ctx.db.session() as session:
        document = ctx.document(session, document_id)
        safe_name = redact_national_ids(document.filename)
        tables = ctx.tables(document)

    results: list[IntakeTableResult] = []
    for idx, table in enumerate(tables, start=1):
        mapping, source = code_mapping(table, ctx)
        is_payroll = sufficient(mapping)
        proposed: list[ProposedRule] = []
        if is_payroll and source in ("fuzzy", "arithmetic"):
            for raw_col, mapped_field in zip(table.header, mapping):
                if mapped_field:
                    proposed.append(
                        ProposedRule(
                            table_number=idx,
                            raw_column=redact_national_ids(raw_col),
                            suggested_field=mapped_field,
                            source=source,
                            reason_ar=f"اقتراح آلي عبر ({source}) — يحتاج اعتماد المحاسب قبل الحفظ في الذاكرة.",
                        )
                    )
        elif is_payroll:
            for raw_col, mapped_field in zip(table.header, mapping):
                if mapped_field is None and raw_col.strip():
                    proposed.append(
                        ProposedRule(
                            table_number=idx,
                            raw_column=redact_national_ids(raw_col),
                            suggested_field=None,
                            source="unmapped",
                            reason_ar="عمود غير مرتبط بحقل رواتب قياسي؛ يُترك دون تخمين حتى يقرره المحاسب.",
                        )
                    )
        results.append(
            IntakeTableResult(
                table_number=idx,
                table=table,
                mapping=mapping,
                mapping_source=source,
                is_payroll=is_payroll,
                proposed_rules=proposed,
            )
        )
    return safe_name, results


# ---------------------------------------------------------------------- Sub-Agent 2: Cleaning
def run_cleaning_subagent(
    intake_tables: list[IntakeTableResult],
    *,
    check_outliers: bool = True,
) -> list[CleaningResult]:
    """Runs deterministic cleaning on every payroll table discovered by Intake."""
    return [
        clean_table(item.table, item.mapping, mapping_source=item.mapping_source, check_outliers=check_outliers)
        for item in intake_tables
        if item.is_payroll
    ]


# ---------------------------------------------------------------------- Sub-Agent 3: Audit (+ pandas comparison)
def run_audit_subagent(cleaning_results: list[CleaningResult]) -> AuditSummary:
    input_total = sum(r.input_row_count for r in cleaning_results)
    clean_total = sum(len(r.clean_rows) for r in cleaning_results)
    issue_row_total = sum(len(r.issue_rows) for r in cleaning_results)

    by_code: Counter[str] = Counter()
    by_severity: Counter[str] = Counter()
    totals: dict[str, float] = {f: 0.0 for f in AMOUNT_FIELDS}

    for res in cleaning_results:
        for item in res.issues:
            by_code[item.reason_code] += 1
            by_severity[item.severity] += 1
        for f in AMOUNT_FIELDS:
            totals[f] += float(res.totals.get(f, 0.0))

    return AuditSummary(
        input_row_count=input_total,
        clean_row_count=clean_total,
        issue_row_count=issue_row_total,
        issue_counts_by_code=dict(by_code.most_common()),
        issue_counts_by_severity=dict(by_severity.most_common()),
        totals={k: round(v, 2) for k, v in totals.items()},
        discrepancy_count=by_code.get("arithmetic_discrepancy", 0),
        duplicate_id_count=by_code.get("duplicate_employee_id", 0),
        outlier_count=by_code.get("salary_outlier", 0),
    )


def _rows_to_dataframe(results: list[CleaningResult]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for res in results:
        for row in res.clean_rows:
            emp_id = str(row.record.get("employee_id") or "").strip()
            emp_name = str(row.record.get("employee_name") or "").strip()
            key = emp_id or emp_name
            if not key:
                continue
            rows.append({
                "_key": key,
                "label": redact_national_ids(emp_name or emp_id),
                "net_salary": float(row.record.get("net_salary") or 0.0),
            })
    if not rows:
        return pd.DataFrame(columns=["_key", "label", "net_salary"])
    df = pd.DataFrame(rows)
    return df.groupby("_key", as_index=False).agg({"label": "first", "net_salary": "sum"})


def compare_payroll_results(
    previous_results: list[CleaningResult],
    current_results: list[CleaningResult],
    *,
    previous_doc_id: int | None = None,
    current_doc_id: int | None = None,
    top_n: int = 5,
) -> ComparisonSummary:
    """Deterministic `pandas` period-over-period comparison over cleaned payroll rows."""
    prev_df = _rows_to_dataframe(previous_results).rename(columns={"label": "prev_label", "net_salary": "prev_net"})
    curr_df = _rows_to_dataframe(current_results).rename(columns={"label": "curr_label", "net_salary": "curr_net"})

    merged = prev_df.merge(curr_df, on="_key", how="outer")
    if merged.empty:
        return ComparisonSummary(
            previous_doc_id=previous_doc_id,
            current_doc_id=current_doc_id,
            matched_employees=0,
            added_employees=0,
            removed_employees=0,
            changed_net_count=0,
            previous_net_total=0.0,
            current_net_total=0.0,
            net_delta=0.0,
            net_delta_pct=None,
            top_changes=[],
        )

    in_prev = merged["prev_net"].notna()
    in_curr = merged["curr_net"].notna()
    both = in_prev & in_curr

    matched = int(both.sum())
    added = int((~in_prev & in_curr).sum())
    removed = int((in_prev & ~in_curr).sum())

    prev_vals = merged["prev_net"].fillna(0.0)
    curr_vals = merged["curr_net"].fillna(0.0)
    merged["delta"] = curr_vals - prev_vals

    changed_df = merged[both & (merged["delta"].abs() > 0.01)].copy()
    changed_df["abs_delta"] = changed_df["delta"].abs()
    changed_df = changed_df.sort_values("abs_delta", ascending=False)

    top_changes = [
        {
            "key": redact_national_ids(str(r["_key"])),
            "label": redact_national_ids(str(r["curr_label"] if pd.notna(r["curr_label"]) else r["prev_label"])),
            "previous_net": round(float(r["prev_net"]), 2),
            "current_net": round(float(r["curr_net"]), 2),
            "delta": round(float(r["delta"]), 2),
        }
        for _, r in changed_df.head(top_n).iterrows()
    ]

    prev_total = round(float(prev_vals.sum()), 2)
    curr_total = round(float(curr_vals.sum()), 2)
    net_delta = round(curr_total - prev_total, 2)
    pct = round((net_delta / prev_total) * 100.0, 2) if prev_total != 0.0 else None

    return ComparisonSummary(
        previous_doc_id=previous_doc_id,
        current_doc_id=current_doc_id,
        matched_employees=matched,
        added_employees=added,
        removed_employees=removed,
        changed_net_count=int(len(changed_df)),
        previous_net_total=prev_total,
        current_net_total=curr_total,
        net_delta=net_delta,
        net_delta_pct=pct,
        top_changes=top_changes,
    )


# ---------------------------------------------------------------------- Sub-Agent 4: Reporting (Zero-LLM Arabic summary)
def run_reporting_subagent(
    *,
    document_id: int,
    filename: str,
    audit: AuditSummary,
    qa_passed: bool,
    qa_blockers: list[str],
    proposed_rules: list[ProposedRule],
    comparison: ComparisonSummary | None = None,
) -> str:
    """Builds a concise, deterministic Arabic report strictly from verified Python outputs."""
    lines = [
        f"تقرير مراجعة كشف الرواتب #{document_id} — {redact_national_ids(filename)}",
        f"حفظ الصفوف: الإدخال {audit.input_row_count} = {audit.clean_row_count} نظيف + {audit.issue_row_count} ملاحظات (issues).",
        "المجاميع (للصفوف النظيفة، محسوبة بالكود فقط): "
        + "، ".join(f"{FIELD_LABELS_AR.get(k, k)} = {v:,.2f}" for k, v in audit.totals.items()),
    ]
    if audit.issue_counts_by_code:
        top_issues = "، ".join(
            f"{ISSUE_LABELS_AR.get(code, code)} ({count})"
            for code, count in list(audit.issue_counts_by_code.items())[:6]
        )
        lines.append(f"أبرز الملاحظات: {top_issues}.")
    else:
        lines.append("لا توجد ملاحظات أو أخطاء في البيانات.")

    if comparison is not None:
        pct_text = f" ({comparison.net_delta_pct:+.2f}%)" if comparison.net_delta_pct is not None else ""
        lines.append(
            f"المقارنة مع المستند #{comparison.previous_doc_id}: "
            f"مشترك {comparison.matched_employees}، مضاف {comparison.added_employees}، محذوف {comparison.removed_employees}، "
            f"تغيّر الصافي {comparison.net_delta:+,.2f}{pct_text}."
        )

    actionable_rules = [r for r in proposed_rules if r.suggested_field is not None]
    if actionable_rules:
        lines.append(
            f"تنبيه اعتماد بشري: توجد {len(actionable_rules)} قاعدة ربط أعمدة مقترحة لم تُحفظ تلقائياً وتنتظر موافقة المحاسب."
        )

    if qa_passed:
        lines.append("بوابة الجودة (QA Gate): ناجحة.")
    else:
        lines.append("بوابة الجودة (QA Gate): متوقفة — " + "؛ ".join(qa_blockers))

    return redact_national_ids("\n".join(lines))


# ---------------------------------------------------------------------- Full deterministic pipeline
def run_payroll_pipeline(
    ctx: AgentContext,
    document_id: int,
    *,
    compare_with_document_id: int | None = None,
    check_outliers: bool = True,
    probe_tier: bool = False,
    export_fmt: Literal["csv", "xlsx"] | None = None,
) -> PayrollPipelineReport:
    """Runs the complete Zero-LLM payroll team: Intake -> Cleaning -> Audit -> optional compare -> QA Gate -> Reporting."""
    tier: TierRecommendation | None = None
    if probe_tier:
        tier = resolve_runtime_tier(
            disk_path=ctx.settings.storage_dir,
            llm_base_url=ctx.settings.llm_base_url,
            configured_model=ctx.settings.llm_model or None,
            check_ollama=bool(ctx.settings.llm_base_url),
        )

    filename, intake_tables = run_intake_subagent(ctx, document_id)
    if not any(t.is_payroll for t in intake_tables):
        raise ToolInputError(f"المستند #{document_id} لا يحتوي جدول رواتب مقروءاً.")

    cleaning_results = run_cleaning_subagent(intake_tables, check_outliers=check_outliers)
    audit = run_audit_subagent(cleaning_results)
    proposed_rules = [rule for t in intake_tables for rule in t.proposed_rules]

    comparison: ComparisonSummary | None = None
    if compare_with_document_id is not None:
        _, prev_intake = run_intake_subagent(ctx, compare_with_document_id)
        prev_clean = run_cleaning_subagent(prev_intake, check_outliers=check_outliers)
        comparison = compare_payroll_results(
            prev_clean,
            cleaning_results,
            previous_doc_id=compare_with_document_id,
            current_doc_id=document_id,
        )

    actionable_rules = [r for r in proposed_rules if r.suggested_field is not None]
    preliminary_qa = [
        evaluate_qa_gate(
            res,
            proposed_rules=actionable_rules,
            rules_persisted=False,
            rules_approved=False,
        )
        for res in cleaning_results
    ]
    prelim_blockers = [b for q in preliminary_qa for b in q.blockers]

    report_ar = run_reporting_subagent(
        document_id=document_id,
        filename=filename,
        audit=audit,
        qa_passed=not prelim_blockers,
        qa_blockers=prelim_blockers,
        proposed_rules=proposed_rules,
        comparison=comparison,
    )

    final_qa = [
        evaluate_qa_gate(
            res,
            report_text=report_ar,
            allowed_case_ids=(),
            proposed_rules=actionable_rules,
            rules_persisted=False,
            rules_approved=False,
        )
        for res in cleaning_results
    ]
    qa_passed = all(q.passed for q in final_qa)

    exported_files: dict[str, str] = {}
    if export_fmt is not None:
        if not qa_passed:
            raise ToolInputError("تعذر التصدير لأن بوابة الجودة (QA Gate) لم تنجح.")
        for idx, res in enumerate(cleaning_results, start=1):
            suffix_id = document_id if len(cleaning_results) == 1 else f"{document_id}-t{idx}"
            paths = write_cleaning_exports(res, ctx.exports_dir, suffix_id, fmt=export_fmt)  # type: ignore[arg-type]
            for label, path in paths.items():
                key = label if len(cleaning_results) == 1 else f"table_{idx}_{label}"
                exported_files[key] = str(path)

    return PayrollPipelineReport(
        document_id=document_id,
        filename=filename,
        tier=tier,
        intake_tables=intake_tables,
        cleaning_results=cleaning_results,
        audit=audit,
        comparison=comparison,
        qa_results=final_qa,
        qa_passed=qa_passed,
        proposed_rules=proposed_rules,
        report_ar=report_ar,
        exported_files=exported_files,
    )


# ---------------------------------------------------------------------- optional local-LLM tool wrappers
@function_tool
def clean_and_audit_payroll_tool(ctx: RunContextWrapper[AgentContext], document_id: int) -> str:
    """Run the deterministic Zero-LLM payroll pipeline (Intake, Cleaning, Audit, QA Gate, Reporting) on a document id.
    Does not save rules and does not write files.

    Args:
        document_id: The document's id in the system.
    """
    return run_payroll_pipeline(ctx.context, document_id).report_ar


@function_tool
def compare_payroll_documents_tool(
    ctx: RunContextWrapper[AgentContext],
    previous_document_id: int,
    current_document_id: int,
) -> str:
    """Compare two payroll documents deterministically with pandas (matched, added, removed, net delta).

    Args:
        previous_document_id: Earlier period document id.
        current_document_id: Current period document id.
    """
    return run_payroll_pipeline(
        ctx.context,
        current_document_id,
        compare_with_document_id=previous_document_id,
    ).report_ar


@function_tool(needs_approval=True)
def export_clean_and_issues_tool(
    ctx: RunContextWrapper[AgentContext],
    document_id: int,
    fmt: str = "xlsx",
) -> str:
    """Export cleaned rows and the issues report to storage/exports/ (original untouched). Requires user approval.

    Args:
        document_id: The document's id in the system.
        fmt: Export format, "xlsx" (default) or "csv".
    """
    if fmt not in ("csv", "xlsx"):
        raise ToolInputError("الصيغة المسموحة للتصدير هي csv أو xlsx فقط.")
    report = run_payroll_pipeline(ctx.context, document_id, export_fmt=fmt)  # type: ignore[arg-type]
    paths = "، ".join(f"{k}: {v}" for k, v in report.exported_files.items())
    return f"{report.report_ar}\nالملفات المصدّرة (الأصل لم يُمس): {paths}"


TEAM_INSTRUCTIONS = """أنت منسّق فريق وكلاء قسم الرواتب المحلي داخل نظام HR Analysis (معزول 100% على هذا الجهاز).
كل الحسابات والتنظيف والمقارنات وبوابة الجودة تتم بالكود فقط عبر الأدوات — لا تحسب ذهنياً ولا تخترع أرقاماً.
أي تصدير لملفات جديدة يتطلب موافقة المحاسب الصريحة. أجب بالعربية بإيجاز عملي."""


def build_payroll_team_agent(model=None) -> Agent[AgentContext]:
    """Optional local-LLM orchestrator over the deterministic payroll pipeline (requires hardware_probe approval)."""
    return Agent[AgentContext](
        name="payroll_team_supervisor",
        instructions=TEAM_INSTRUCTIONS,
        model=model if model is not None else build_local_model(),
        tools=[clean_and_audit_payroll_tool, compare_payroll_documents_tool, export_clean_and_issues_tool],
    )
