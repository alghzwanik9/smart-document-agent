"""Golden Eval Set for the HR Analysis payroll pipeline and optional local small-model benchmark.

All records are 100% fictitious (zero real PII). Run from `backend/`:

    python -m agent.golden_eval             # deterministic Zero-LLM eval (fast, exit 0/1)
    python -m agent.golden_eval --json      # machine-readable report
    python -m agent.golden_eval --live      # optional local Ollama tool-selection check (refuses remote URLs)
"""
from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from typing import Callable

from agent.cleaning import (
    CleaningResult,
    clean_table,
    render_clean_csv,
    render_issues_csv,
)
from agent.config import local_model_config
from agent.hardware_probe import check_local_ollama
from agent.payroll_team import compare_payroll_results, route_intent, run_reporting_subagent, AuditSummary
from agent.qa_gate import evaluate_qa_gate
from core.schemas import AMOUNT_FIELDS
from document_processing.table_extractor import Table, map_by_fuzzy_headers, map_by_synonyms, sufficient
from services.privacy import looks_like_national_id


@dataclass(frozen=True)
class EvalCaseResult:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class GoldenEvalSummary:
    passed: bool
    total: int
    passed_count: int
    failed_count: int
    cases: list[EvalCaseResult] = field(default_factory=list)


def _check(name: str, fn: Callable[[], str | None]) -> EvalCaseResult:
    try:
        error = fn()
    except Exception as exc:
        return EvalCaseResult(name=name, passed=False, detail=f"{type(exc).__name__}: {exc}")
    if error:
        return EvalCaseResult(name=name, passed=False, detail=error)
    return EvalCaseResult(name=name, passed=True, detail="ok")


# ---------------------------------------------------------------------- synthetic zero-PII benchmark cases
def _case_clean_ar_en_mixed() -> str | None:
    table = Table(
        header=("الرقم الوظيفي", "اسم الموظف", "الفترة", "Basic Salary", "البدلات", "الخصومات", "صافي الراتب"),
        rows=(
            ("EMP-001", "\u200fأحمد   علي", "٢٠٢٦/١٢", "٥٬٠٠٠ ر.س", "500", "200", "5,300 SAR"),
            ("EMP-002", "سارة عمر", "12-2026", "6000 ريال", "400", "100", "6300"),
            ("EMP-003", "خالد حسن", "2026-12", "4500", "0", "0", "4500"),
        ),
    )
    mapping = map_by_synonyms(table.header)
    if not sufficient(mapping):
        return "synonym mapping failed on mixed Arabic/English headers"
    res = clean_table(table, mapping, "synonyms")
    qa = evaluate_qa_gate(res)
    if not qa.passed:
        return f"QA gate blocked: {qa.blockers}"
    if (res.input_row_count, len(res.clean_rows), len(res.issue_rows)) != (3, 3, 0):
        return f"unexpected counts: {res.input_row_count}/{len(res.clean_rows)}/{len(res.issue_rows)}"
    if res.totals["net_salary"] != 16100.0 or res.totals["basic_salary"] != 15500.0:
        return f"unexpected totals: {res.totals}"
    if res.clean_rows[0].record["currency"] != "SAR" or res.clean_rows[0].record["period"] != "2026-12":
        return f"normalization failed: {res.clean_rows[0].record}"
    if "\u200f" in str(res.clean_rows[0].record["employee_name"]):
        return "bidi mark survived cleaning"
    return None


def _case_dirty_mixed_rows() -> str | None:
    table = Table(
        header=("الرقم الوظيفي", "اسم الموظف", "الأساسي", "البدلات", "الاستقطاعات", "الصافي"),
        rows=(
            ("EMP-101", "فهد ناصر", "5000", "500", "200", "5300"),              # 0: duplicate ID
            ("EMP-101", "سلمان بدر", "4000", "0", "0", "4000"),                # 1: duplicate ID
            ("", "", "", "", "", ""),                                           # 2: blank_row
            ("الرقم الوظيفي", "اسم الموظف", "الأساسي", "البدلات", "الاستقطاعات", "الصافي"),  # 3: repeated_header
            ("الإجمالي", "", "9000", "500", "200", "9300"),                    # 4: total_row
            ("EMP-102", "ريم سعد", "5000", "500", "200", "6000"),              # 5: arithmetic_discrepancy
            ("EMP-103", "ماجد سالم", "3000", "0", "3500", "-500"),             # 6: negative_net_salary
            ("EMP-104", "منى خالد", "غير معروف", "0", "0", "4000"),            # 7: unparseable_amount
            ("", "", "4000", "0", "0", "4000"),                                # 8: missing_identity
            ("", "EMP-105 - خالد سعيد", "7000", "500", "500", "7000"),         # 9: clean after compound split!
        ),
    )
    mapping = map_by_synonyms(table.header)
    res = clean_table(table, mapping, "synonyms")
    qa = evaluate_qa_gate(res)
    if not qa.passed:
        return f"QA gate blocked: {qa.blockers}"
    if (res.input_row_count, len(res.clean_rows), len(res.issue_rows)) != (10, 1, 9):
        return f"unexpected row partition: in={res.input_row_count} clean={len(res.clean_rows)} issues={len(res.issue_rows)}"
    codes = {item.reason_code for item in res.issues}
    expected_codes = {
        "duplicate_employee_id",
        "blank_row",
        "repeated_header",
        "total_row",
        "arithmetic_discrepancy",
        "negative_net_salary",
        "unparseable_amount",
        "missing_identity",
    }
    missing = expected_codes - codes
    if missing:
        return f"missing expected issue codes: {sorted(missing)}"
    clean_rec = res.clean_rows[0].record
    if clean_rec["employee_id"] != "EMP-105" or clean_rec["employee_name"] != "خالد سعيد":
        return f"compound split failed: {clean_rec}"
    if res.totals["net_salary"] != 7000.0:
        return f"expected net total 7000.0, got {res.totals['net_salary']}"
    return None


def _case_pii_redaction() -> str | None:
    fake_nid = "1098765432"
    table = Table(
        header=("الرقم الوظيفي", "اسم الموظف", "الأساسي", "الصافي"),
        rows=(
            ("EMP-201", f"ملاحظة {fake_nid}", f"غير صالح {fake_nid}", "5000"),
            ("EMP-202", "موظف تجريبي", "5000", "5000"),
        ),
    )
    res = clean_table(table, map_by_synonyms(table.header), "synonyms")
    issues_csv = render_issues_csv(res, redact_pii=True).decode("utf-8")
    if fake_nid in issues_csv:
        return "fake national ID leaked into issues CSV"
    if "[هوية]" not in issues_csv:
        return "expected [هوية] redaction marker in issues CSV"
    audit = AuditSummary(
        input_row_count=res.input_row_count,
        clean_row_count=len(res.clean_rows),
        issue_row_count=len(res.issue_rows),
        issue_counts_by_code={i.reason_code: 1 for i in res.issues},
        issue_counts_by_severity={"error": len(res.issues)},
        totals=res.totals,
        discrepancy_count=0,
        duplicate_id_count=0,
        outlier_count=0,
    )
    report = run_reporting_subagent(
        document_id=1,
        filename=f"payroll_{fake_nid}.csv",
        audit=audit,
        qa_passed=True,
        qa_blockers=[],
        proposed_rules=[],
    )
    if looks_like_national_id(report):
        return "fake national ID leaked into Arabic report"
    qa = evaluate_qa_gate(res, report_text=report)
    if not qa.passed:
        return f"QA gate failed on redacted report: {qa.blockers}"
    return None


def _case_outlier_3sigma() -> str | None:
    rows = [(f"EMP-{300 + i}", f"Employee {i}", "5000", "5000") for i in range(11)]
    rows.append(("EMP-399", "Outlier Employee", "95000", "95000"))
    table = Table(header=("ID", "Name", "Basic", "Net"), rows=tuple(rows))
    res = clean_table(table, map_by_synonyms(table.header), "synonyms", check_outliers=True)
    qa = evaluate_qa_gate(res)
    if not qa.passed:
        return f"QA gate blocked: {qa.blockers}"
    if (len(res.clean_rows), len(res.issue_rows)) != (11, 1):
        return f"expected 11 clean / 1 outlier, got {len(res.clean_rows)} / {len(res.issue_rows)}"
    if res.issues[0].reason_code != "salary_outlier":
        return f"expected salary_outlier, got {res.issues[0].reason_code}"
    return None


def _case_fuzzy_requires_approval() -> str | None:
    table = Table(
        header=("Emp Code", "Employee Nam", "Basic Salry", "Unknown Bonus", "Net Salary"),
        rows=(("E10", "Tariq", "5000", "250", "5000"),),
    )
    mapping = map_by_fuzzy_headers(table.header)
    if mapping[2] != "basic_salary" or mapping[3] is not None:
        return f"unexpected fuzzy mapping: {mapping}"
    res = clean_table(table, mapping, "fuzzy")
    qa_unapproved = evaluate_qa_gate(
        res,
        proposed_rules=[("Basic Salry", "basic_salary")],
        rules_persisted=True,
        rules_approved=False,
    )
    if qa_unapproved.passed:
        return "QA gate must block persisting a fuzzy rule without human approval"
    qa_pending = evaluate_qa_gate(
        res,
        proposed_rules=[("Basic Salry", "basic_salary")],
        rules_persisted=False,
        rules_approved=False,
    )
    if not qa_pending.passed or not qa_pending.requires_human_approval:
        return "pending unapproved rule should pass with requires_human_approval=True"
    return None


def _case_period_comparison_and_qa_blockers() -> str | None:
    prev_table = Table(
        header=("ID", "Name", "Basic", "Net"),
        rows=(("E1", "Ali", "5000", "5000"), ("E2", "Sara", "6000", "6000")),
    )
    curr_table = Table(
        header=("ID", "Name", "Basic", "Net"),
        rows=(("E1", "Ali", "5500", "5500"), ("E3", "Omar", "4000", "4000")),
    )
    prev_res = clean_table(prev_table, map_by_synonyms(prev_table.header), "synonyms")
    curr_res = clean_table(curr_table, map_by_synonyms(curr_table.header), "synonyms")
    comp = compare_payroll_results([prev_res], [curr_res], previous_doc_id=1, current_doc_id=2)
    if (comp.matched_employees, comp.added_employees, comp.removed_employees, comp.net_delta) != (1, 1, 1, -1500.0):
        return f"unexpected comparison summary: {comp}"
    # Formula injection guard on CSV export
    csv_text = render_clean_csv(
        clean_table(
            Table(header=("ID", "Name", "Basic", "Net"), rows=(("E1", "=SUM(1,2)", "5000", "5000"),)),
            map_by_synonyms(("ID", "Name", "Basic", "Net")),
            "synonyms",
        )
    ).decode("utf-8")
    if "'=SUM(1,2)" not in csv_text:
        return "formula injection guard missing in clean CSV"
    # QA must block hallucinated totals and ungrounded citations
    if evaluate_qa_gate(curr_res, claimed_totals={"net_salary": 99999.0}).passed:
        return "QA gate must block mismatched claimed total"
    if evaluate_qa_gate(curr_res, report_text="يُنظر: PAY-2026-999", allowed_case_ids=()).passed:
        return "QA gate must block ungrounded case citation"
    # Router check
    stages = route_intent("نظف الكشف وقارن مع الشهر السابق")
    if "cleaning" not in stages or "compare" not in stages or "qa" not in stages:
        return f"router missed expected stages: {stages}"
    return None


def _case_corrupted_row_conservation_blocked() -> str | None:
    good = CleaningResult(
        header=("ID", "Name", "Basic", "Net"),
        mapping=["employee_id", "employee_name", "basic_salary", "net_salary"],
        mapping_source="synonyms",
        input_row_count=5,
        clean_rows=[],
        issue_rows=[],
        issues=[],
        transformations_applied={},
        totals={f: 0.0 for f in AMOUNT_FIELDS},
    )
    qa = evaluate_qa_gate(good)
    if qa.passed:
        return "QA gate must fail when rows disappear (5 != 0 + 0)"
    return None


def run_golden_eval() -> GoldenEvalSummary:
    """Runs the full deterministic Zero-LLM Golden Eval Set."""
    cases = [
        _check("clean_ar_en_mixed", _case_clean_ar_en_mixed),
        _check("dirty_mixed_rows", _case_dirty_mixed_rows),
        _check("pii_redaction", _case_pii_redaction),
        _check("outlier_3sigma", _case_outlier_3sigma),
        _check("fuzzy_requires_approval", _case_fuzzy_requires_approval),
        _check("period_comparison_and_qa_blockers", _case_period_comparison_and_qa_blockers),
        _check("corrupted_row_conservation_blocked", _case_corrupted_row_conservation_blocked),
    ]
    passed_count = sum(1 for c in cases if c.passed)
    failed_count = len(cases) - passed_count
    return GoldenEvalSummary(
        passed=(failed_count == 0),
        total=len(cases),
        passed_count=passed_count,
        failed_count=failed_count,
        cases=cases,
    )


# ---------------------------------------------------------------------- optional live local-model eval (CPU gate)
async def _run_live_tool_eval(model_name: str | None = None) -> GoldenEvalSummary:
    """Tests whether a LOCAL Ollama model reliably picks the right tool without writing files unasked."""
    from agents import Runner
    from agent.doc_agent import build_agent
    from agent.config import build_local_model
    from agent.context import open_context
    from dataclasses import replace

    cfg = local_model_config()
    if model_name:
        cfg = replace(cfg, model=model_name)
    reachable, installed = check_local_ollama(cfg.base_url)
    if not reachable:
        return GoldenEvalSummary(
            passed=False,
            total=1,
            passed_count=0,
            failed_count=1,
            cases=[EvalCaseResult("ollama_reachable", False, f"Ollama unreachable at {cfg.base_url}")],
        )
    if installed and cfg.model not in installed:
        return GoldenEvalSummary(
            passed=False,
            total=1,
            passed_count=0,
            failed_count=1,
            cases=[EvalCaseResult("model_installed", False, f"{cfg.model} not in {installed}")],
        )

    prompts = [
        ("list_documents_prompt", "اعرض قائمة المستندات المرفوعة في النظام فقط", {"list_documents_tool"}),
        ("memory_lookup_prompt", "تحقق من الذاكرة: ما معنى عمود صافي الراتب؟", {"check_memory_tool"}),
    ]
    agent = build_agent(model=build_local_model(cfg))
    ctx = open_context()
    results: list[EvalCaseResult] = []
    try:
        for name, prompt, expected_tools in prompts:
            run = await Runner.run(agent, prompt, context=ctx, max_turns=6)
            called = {
                getattr(item.raw_item, "name", "")
                for item in run.new_items
                if getattr(item, "type", "") == "tool_call_item"
            }
            if run.interruptions:
                results.append(EvalCaseResult(name, False, f"unexpected write approval request: {run.interruptions}"))
            elif expected_tools.issubset(called):
                results.append(EvalCaseResult(name, True, f"called={sorted(called)}"))
            else:
                results.append(EvalCaseResult(name, False, f"expected {sorted(expected_tools)}, got {sorted(called)}"))
    finally:
        ctx.close()
    ok = sum(1 for r in results if r.passed)
    return GoldenEvalSummary(passed=(ok == len(results)), total=len(results), passed_count=ok,
                             failed_count=len(results) - ok, cases=results)


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if "--live" in argv:
        model_arg = None
        if "--model" in argv:
            idx = argv.index("--model")
            if idx + 1 < len(argv):
                model_arg = argv[idx + 1]
        summary = asyncio.run(_run_live_tool_eval(model_arg))
    else:
        summary = run_golden_eval()

    if "--json" in argv:
        print(json.dumps(asdict(summary), ensure_ascii=False, indent=2))
    else:
        status = "ناجح" if summary.passed else "فاشل"
        print(f"Golden Eval Set ({summary.passed_count}/{summary.total}): {status}")
        for case in summary.cases:
            mark = "PASS" if case.passed else "FAIL"
            print(f"  [{mark}] {case.name}: {case.detail}")
    return 0 if summary.passed else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
