"""Step 12 Phase B tests: Hardware Probe, Cleaning Agent (+ issues report), QA Gate, Payroll Sub-Agent Team & Router,
and the deterministic Golden Eval Set. Zero LLM required, zero network calls, zero real PII."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from openpyxl import load_workbook
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

from agent.cleaning import (
    CleanRow,
    CleaningResult,
    clean_table,
    parse_clean_amount,
    render_clean_csv,
    render_clean_and_issues_xlsx,
    render_issues_csv,
    split_compound_employee,
    write_cleaning_exports,
)
from agent.config import RemoteModelRefused
from agent.context import AgentContext
from agent.golden_eval import run_golden_eval
from agent.hardware_probe import (
    HardwareProfile,
    _parse_nvidia_smi,
    check_local_ollama,
    probe_hardware,
    resolve_runtime_tier,
    select_tier,
)
from agent.payroll_team import (
    build_payroll_team_agent,
    compare_payroll_results,
    route_intent,
    run_payroll_pipeline,
)
from agent.qa_gate import evaluate_qa_gate, verify_memory_entry_safe
from agents import ModelResponse, Usage
from agents.models.interface import Model
from core.schemas import AMOUNT_FIELDS
from document_processing.table_extractor import Table, fingerprint, map_by_synonyms
from tests import samples
from tests.test_documents_api import upload

FAKE_NID = "1098765432"


def context_of(client) -> AgentContext:
    state = client.app.state
    return AgentContext(settings=state.settings, db=state.db, learning=state.learning, layouts=state.layouts)


class ScriptedModel(Model):
    def __init__(self, steps):
        self.steps = list(steps)

    async def get_response(self, system_instructions, input, model_settings, tools, output_schema, handoffs, tracing,
                           *, previous_response_id=None, conversation_id=None, prompt=None):
        return ModelResponse(output=[self.steps.pop(0)], usage=Usage(), response_id=None)

    def stream_response(self, *args, **kwargs):
        raise NotImplementedError


def _tool_call(name: str, **arguments) -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(
        id="fc_1", call_id="call_1", name=name, arguments=json.dumps(arguments),
        type="function_call", status="completed",
    )


def _reply(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(
        id="msg_1", role="assistant", status="completed", type="message",
        content=[ResponseOutputText(text=text, type="output_text", annotations=[])],
    )


# ---------------------------------------------------------------------- Hardware Probe
def test_hardware_probe_selects_expected_tiers():
    low_cpu = HardwareProfile(cpu_count=2, ram_total_gb=8.0, ram_available_gb=4.0, disk_free_gb=20.0)
    r0 = select_tier(low_cpu)
    assert r0.tier == "level_0_zero_llm" and not r0.use_llm and r0.recommended_model is None

    mid_cpu = HardwareProfile(cpu_count=4, ram_total_gb=16.0, ram_available_gb=10.0, disk_free_gb=20.0)
    r1_blocked = select_tier(mid_cpu, cpu_eval_passed=False)
    assert r1_blocked.tier == "level_0_zero_llm" and not r1_blocked.use_llm
    r1_ok = select_tier(mid_cpu, cpu_eval_passed=True)
    assert r1_ok.tier == "level_1_small_cpu" and r1_ok.use_llm and r1_ok.recommended_model == "qwen2.5:3b"

    gpu_8g = HardwareProfile(
        cpu_count=8, ram_total_gb=16.0, ram_available_gb=10.0, disk_free_gb=30.0,
        gpu_name="RTX 2060 SUPER", gpu_vram_gb=8.0,
    )
    r2 = select_tier(gpu_8g)
    assert r2.tier == "level_2_local_7b" and r2.use_llm and r2.recommended_model == "qwen2.5:7b"

    high_cpu = HardwareProfile(cpu_count=8, ram_total_gb=32.0, ram_available_gb=20.0, disk_free_gb=30.0)
    r2_cpu = select_tier(high_cpu)
    assert r2_cpu.tier == "level_2_local_7b" and r2_cpu.use_llm and r2_cpu.warnings_ar

    gpu_16g = HardwareProfile(
        cpu_count=8, ram_total_gb=32.0, ram_available_gb=24.0, disk_free_gb=50.0,
        gpu_name="RTX 4090", gpu_vram_gb=16.0,
    )
    r3 = select_tier(gpu_16g)
    assert r3.tier == "level_3_local_14b" and r3.use_llm and r3.recommended_model == "qwen2.5:14b"


def test_hardware_probe_disk_guard_and_modes():
    gpu_16g_low_disk = HardwareProfile(
        cpu_count=8, ram_total_gb=32.0, ram_available_gb=24.0, disk_free_gb=5.0,
        gpu_name="RTX 4090", gpu_vram_gb=16.0,
    )
    # Level 3 -> Level 2 -> Level 1 (blocked because eval not passed) -> Level 0
    rec = select_tier(gpu_16g_low_disk, cpu_eval_passed=False)
    assert rec.tier == "level_0_zero_llm" and not rec.use_llm and rec.warnings_ar

    forced_zero = select_tier(
        HardwareProfile(cpu_count=8, ram_total_gb=32.0, ram_available_gb=24.0, disk_free_gb=50.0, gpu_vram_gb=16.0),
        agent_mode="zero_llm",
    )
    assert forced_zero.tier == "level_0_zero_llm" and not forced_zero.use_llm

    with pytest.raises(ValueError, match="AGENT_MODE"):
        select_tier(gpu_16g_low_disk, agent_mode="cloud")


def test_hardware_probe_parses_nvidia_smi_and_refuses_remote_ollama(monkeypatch):
    assert _parse_nvidia_smi("GPU A, 4096\nGPU B, 8192\n") == ("GPU B", 8.0)
    assert _parse_nvidia_smi(None) == (None, 0.0)

    profile = probe_hardware(gpu_reader=lambda: "Mock GPU, 8192")
    assert profile.gpu_name == "Mock GPU" and profile.gpu_vram_gb == 8.0 and profile.cpu_count >= 1

    with pytest.raises(RemoteModelRefused):
        check_local_ollama("https://generativelanguage.googleapis.com/v1")

    def boom(*args, **kwargs):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", boom)
    rec = resolve_runtime_tier(
        llm_base_url="http://localhost:11434/v1",
        gpu_reader=lambda: "Mock GPU, 8192",
    )
    assert rec.tier == "level_0_zero_llm" and not rec.use_llm and rec.ollama_reachable is False


# ---------------------------------------------------------------------- Cleaning Agent
def test_parse_clean_amount_and_compound_employee_rules():
    amount, cur, transforms, failed = parse_clean_amount("٥٬٢٥٠٫٥٠ ر.س")
    assert (amount, cur, failed) == (5250.5, "SAR", False)
    assert "normalized_digits" in transforms and "split_currency:SAR" in transforms

    assert parse_clean_amount("لا يوجد") == (None, None, [], False)
    assert parse_clean_amount("غير مفهوم")[3] is True
    assert parse_clean_amount("bonus 500 extra")[3] is True
    assert parse_clean_amount("NaN")[3] is True

    assert split_compound_employee("EMP-001 - أحمد علي") == ("أحمد علي", "EMP-001")
    assert split_compound_employee("أحمد علي (HR_42)") == ("أحمد علي", "HR_42")
    assert split_compound_employee("عبدالرحمن - فرع جدة") is None


def test_clean_table_preserves_every_row_and_exports_safely(tmp_path: Path):
    table = Table(
        header=("الرقم الوظيفي", "اسم الموظف", "الفترة", "الأساسي", "البدلات", "الاستقطاعات", "الصافي"),
        rows=(
            ("EMP-01", "\u200f=SUM(1,2)", "٢٠٢٦/١٢", "5000 ر.س", "500", "200", "5300"),
            ("EMP-02", f"سجل {FAKE_NID}", "2026/12", f"سيء {FAKE_NID}", "0", "0", "4000"),
            ("الإجمالي", "", "", "5000", "500", "200", "9300"),
            ("", "", "", "", "", "", ""),
            ("EMP-03", "ماجد سالم", "2026-12", "0", "0", "0", "0"),
            ("EMP-04", "ندى علي", "2026-12", "5000", "0", "5500", "-500"),
        ),
    )
    res = clean_table(table, map_by_synonyms(table.header), "synonyms")
    assert res.input_row_count == len(res.clean_rows) + len(res.issue_rows) == 6
    assert len(res.clean_rows) == 1 and len(res.issue_rows) == 5

    codes = {i.reason_code for i in res.issues}
    assert {"unparseable_amount", "total_row", "blank_row", "non_positive_basic_salary", "negative_net_salary"} <= codes

    # Formula injection guarded on CSV and national ID masked on issues CSV
    clean_csv = render_clean_csv(res).decode("utf-8")
    issues_csv = render_issues_csv(res, redact_pii=True).decode("utf-8")
    assert "'=SUM(1,2)" in clean_csv
    assert FAKE_NID not in issues_csv and "[هوية]" in issues_csv

    # XLSX bundle contains all 3 RTL sheets with reconciliation row
    xlsx_bytes = render_clean_and_issues_xlsx(res, redact_pii=True)
    wb = load_workbook(BytesIO(xlsx_bytes))
    assert wb.sheetnames == ["البيانات_النظيفة", "الملاحظات_issues", "ملخص_الجودة"]
    assert wb["البيانات_النظيفة"].views.sheetView[0].rightToLeft is True
    assert wb["ملخص_الجودة"]["B2"].value == 6
    assert wb["ملخص_الجودة"]["B5"].value == "سليم"

    written = write_cleaning_exports(res, tmp_path / "exports", 7, fmt="csv")
    assert set(written) == {"clean", "issues"}
    assert all(p.is_file() for p in written.values())


# ---------------------------------------------------------------------- QA Gate
def test_qa_gate_blocks_bad_states():
    row = CleanRow(row_index=0, record={"employee_id": "E1", "basic_salary": 5000.0, "net_salary": 5000.0})
    good = CleaningResult(
        header=("ID", "Basic", "Net"),
        mapping=["employee_id", "basic_salary", "net_salary"],
        mapping_source="synonyms",
        input_row_count=1,
        clean_rows=[row],
        issue_rows=[],
        issues=[],
        transformations_applied={},
        totals={"basic_salary": 5000.0, "allowances": 0.0, "deductions": 0.0, "net_salary": 5000.0},
    )
    assert evaluate_qa_gate(good).passed

    # Duplicate/missing index
    dup = CleaningResult(**{**good.__dict__, "input_row_count": 2, "clean_rows": [row, row]})
    assert not evaluate_qa_gate(dup).passed

    # Tampered total
    tampered = CleaningResult(**{**good.__dict__, "totals": {**good.totals, "net_salary": 1.0}})
    assert not evaluate_qa_gate(tampered).passed

    # Hallucinated LLM total
    assert not evaluate_qa_gate(good, claimed_totals={"net_salary": 9999.0}).passed

    # PII leak
    assert not evaluate_qa_gate(good, report_text=f"موظف {FAKE_NID}").passed
    assert not verify_memory_entry_safe(FAKE_NID, "E1").passed

    # Citation grounding
    assert not evaluate_qa_gate(good, report_text="يُنظر: PAY-2026-001", allowed_case_ids=()).passed
    assert evaluate_qa_gate(good, report_text="يُنظر: PAY-2026-001", allowed_case_ids=("PAY-2026-001",)).passed

    # Rule persistence requires approval
    assert not evaluate_qa_gate(good, proposed_rules=[("X", "allowances")], rules_persisted=True, rules_approved=False).passed
    pending = evaluate_qa_gate(good, proposed_rules=[("X", "allowances")], rules_persisted=False, rules_approved=False)
    assert pending.passed and pending.requires_human_approval


# ---------------------------------------------------------------------- Payroll Team & Router
def test_route_intent_is_deterministic():
    assert route_intent("اعرض الأعمدة فقط") == ["intake"]
    assert "cleaning" in route_intent("نظّف الكشف وطلع ملف issues")
    assert "compare" in route_intent("قارن هذا الكشف بالشهر الماضي")
    assert route_intent("سؤال عام") == ["intake", "cleaning", "audit", "qa", "reporting"]


def test_payroll_pipeline_runs_zero_llm_and_does_not_auto_save_fuzzy_rules(client):
    ctx = context_of(client)
    fuzzy_rows = [
        ("Emp Code", "Employee Nam", "Basic Salry", "Allowances", "Deductions", "Net Salary"),
        ("E01", "Ahmed Ali", "5000", "500", "200", "5300"),
        ("E02", "Sara Omar", "6000", "0", "300", "5700"),
    ]
    doc_id = upload(client, "fuzzy.csv", samples.csv_bytes(fuzzy_rows)).json()["document_id"]

    report = run_payroll_pipeline(ctx, doc_id, probe_tier=False)
    assert report.qa_passed
    assert report.audit.input_row_count == 2
    assert report.audit.clean_row_count == 2
    assert report.audit.totals["net_salary"] == 11000.0
    assert "بوابة الجودة (QA Gate): ناجحة." in report.report_ar
    # Ensure fuzzy layout was NOT auto-saved into layout_mappings
    assert ctx.layouts.get(fingerprint(tuple(fuzzy_rows[0]))) is None


def test_compare_payroll_results_handles_zero_previous_total():
    empty = CleaningResult(
        header=("ID", "Name", "Basic", "Net"),
        mapping=["employee_id", "employee_name", "basic_salary", "net_salary"],
        mapping_source="synonyms",
        input_row_count=0,
        clean_rows=[],
        issue_rows=[],
        issues=[],
        transformations_applied={},
        totals={f: 0.0 for f in AMOUNT_FIELDS},
    )
    curr = clean_table(
        Table(header=("ID", "Name", "Basic", "Net"), rows=(("E1", "Ali", "5000", "5000"),)),
        map_by_synonyms(("ID", "Name", "Basic", "Net")),
        "synonyms",
    )
    comp = compare_payroll_results([empty], [curr], previous_doc_id=1, current_doc_id=2)
    assert comp.added_employees == 1 and comp.net_delta == 5000.0 and comp.net_delta_pct is None


def test_payroll_team_agent_export_requires_approval(client):
    from agents import Runner

    ctx = context_of(client)
    doc_id = upload(client, "clean.csv", samples.csv_bytes()).json()["document_id"]

    async def _run(approve: bool) -> str:
        agent = build_payroll_team_agent(
            model=ScriptedModel([
                _tool_call("export_clean_and_issues_tool", document_id=doc_id, fmt="xlsx"),
                _reply("انتهى"),
            ])
        )
        res = await Runner.run(agent, "صدّر النظيف والملاحظات", context=ctx, max_turns=6)
        assert res.interruptions and res.interruptions[0].name == "export_clean_and_issues_tool"
        state = res.to_state()
        for item in res.interruptions:
            if approve:
                state.approve(item)
            else:
                state.reject(item)
        res2 = await Runner.run(agent, state, context=ctx, max_turns=6)
        return str(res2.final_output)

    assert asyncio.run(_run(False)) == "انتهى"
    assert not ctx.exports_dir.exists() or not list(ctx.exports_dir.iterdir())

    assert asyncio.run(_run(True)) == "انتهى"
    exported = list(ctx.exports_dir.iterdir())
    assert len(exported) == 1 and exported[0].suffix == ".xlsx"


# ---------------------------------------------------------------------- Golden Eval Set
def test_golden_eval_set_passes():
    summary = run_golden_eval()
    assert summary.passed, [c for c in summary.cases if not c.passed]
    assert summary.total == 7 and summary.failed_count == 0


def test_golden_eval_cli_json():
    backend_dir = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-m", "agent.golden_eval", "--json"],
        cwd=str(backend_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    data = json.loads(proc.stdout)
    assert data["passed"] is True and data["total"] == 7
