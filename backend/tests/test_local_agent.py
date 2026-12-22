"""Step 11: the local agent layer. Its tools work on documents by id through the system's own code, its memory is the
system's learning (stored layouts, verified corrections), saving needs the user's approval, and it only talks to a
local model with tracing off."""
from __future__ import annotations

import asyncio
import json
import os

import pytest
from fastapi.testclient import TestClient
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText
from sqlalchemy import select

from agent.config import RemoteModelRefused, is_local_url, local_model_config
from agent.context import AgentContext, ToolInputError
from agent.doc_agent import INSTRUCTIONS, build_agent, run_agent
from agent.memory import lookup_mapping
from agent.tools import (ALL_TOOLS, check_memory, export_corrected_document, inspect_document, list_documents,
                         remember_correction, run_payroll_check)
from agents import ModelResponse, Usage
from agents.models.interface import Model
from core.config import Settings
from core.schemas import FieldDraft
from database.models import ExtractedField, FeedbackLoop
from document_processing import parse_document
from document_processing.llm_extractor import LLMExtractor
from document_processing.table_extractor import find_tables, fingerprint
from main import create_app
from tests import samples
from tests.conftest import FakeExtractor
from tests.test_documents_api import upload

NID = "1098765432"


def context_of(client) -> AgentContext:
    state = client.app.state
    return AgentContext(settings=state.settings, db=state.db, learning=state.learning, layouts=state.layouts)


def add(client, name: str, data: bytes) -> int:
    return upload(client, name, data).json()["document_id"]


def fields_of(client, document_id: int) -> list[ExtractedField]:
    with client.app.state.db.session() as session:
        return session.scalars(select(ExtractedField).where(ExtractedField.document_id == document_id)
                               .order_by(ExtractedField.id)).all()


@pytest.fixture
def ctx(client) -> AgentContext:
    return context_of(client)


# ---------------------------------------------------------------------- reading documents
def test_documents_are_listed_by_id_newest_first(client, ctx):
    first = add(client, "a.csv", samples.csv_bytes())
    second = add(client, "b.csv", samples.csv_bytes(samples.variant_rows(1)))
    text = list_documents(ctx)
    assert text.index(f"#{second}") < text.index(f"#{first}") and "completed" in text


def test_an_empty_system_says_so(ctx):
    assert "لا توجد مستندات" in list_documents(ctx)


def test_inspect_shows_titles_the_code_mapping_and_sample_rows(client, ctx):
    document_id = add(client, "a.csv", samples.csv_bytes())
    text = inspect_document(ctx, document_id)
    assert "Name | ID | Basic | Allowances | Deductions | Net" in text
    assert "Basic → basic_salary" in text and "Net → net_salary" in text and "synonyms" in text
    assert "Ahmed Ali | E001 | 5000" in text and "2 صف" in text


def test_inspect_masks_national_ids_before_they_reach_the_model(client, ctx):
    rows = [("Name", "National ID", "Basic", "Net"), ("Ahmed Ali", NID, 5000, 5000)]
    document_id = add(client, "ids.csv", samples.csv_bytes(rows))
    text = inspect_document(ctx, document_id)
    assert NID not in text and "[هوية]" in text


def test_an_unknown_document_is_a_tool_error_not_a_crash(ctx):
    with pytest.raises(ToolInputError, match="999"):
        inspect_document(ctx, 999)


# ---------------------------------------------------------------------- memory: reading
def test_a_known_title_is_found_and_confirmed(ctx):
    hit = lookup_mapping(ctx, "column_aliases", "  صافي   الراتب ")
    assert hit.canonical_value == "net_salary" and hit.confirmed and hit.source == "synonyms"


def test_a_near_title_is_only_a_suggestion_and_an_unknown_one_is_nothing(ctx):
    guess = lookup_mapping(ctx, "column_aliases", "Basic Salry")
    assert guess is not None and guess.canonical_value == "basic_salary" and not guess.confirmed
    assert "ولا تخمّن" in check_memory(ctx, "column_aliases", "zzqx")


def test_a_wrong_category_is_refused(ctx):
    with pytest.raises(ToolInputError, match="column_aliases"):
        check_memory(ctx, "everything", "x")


# ---------------------------------------------------------------------- memory: writing column names
MYSTERY = [("Name", "ID", "Basic", "Mystery Pay", "Deductions", "Net"),
           ("Ahmed Ali", "E001", 5000, 500, 200, 5300),
           ("Sara Omar", "E002", 6000, 0, 300, 5700)]


def test_a_confirmed_column_name_goes_into_the_stored_layout_the_extractor_reads(client, ctx, settings):
    document_id = add(client, "m.csv", samples.csv_bytes(MYSTERY))
    message = remember_correction(ctx, "column_aliases", "Mystery Pay", "allowances", document_id)
    assert "allowances" in message

    with client.app.state.db.session() as session:
        document = ctx.document(session, document_id)
        text = parse_document(ctx.stored_file(document), document.file_type).text
    table = find_tables(text)[0]
    stored = ctx.layouts.get(fingerprint(table.header))
    assert stored[3] == "allowances" and stored[2] == "basic_salary"
    assert lookup_mapping(ctx, "column_aliases", "Mystery Pay", document_id).source == "stored_layout"

    records = LLMExtractor(settings)._read_tables(text, ctx.layouts)     # titles alone are enough here, yet the
    assert [r.allowances for r in records] == [500, 0]                    # person's naming wins


def test_a_field_name_outside_the_schema_or_a_missing_title_is_refused(client, ctx):
    document_id = add(client, "m.csv", samples.csv_bytes(MYSTERY))
    with pytest.raises(ToolInputError, match="basic_salary"):
        remember_correction(ctx, "column_aliases", "Mystery Pay", "bonus", document_id)
    with pytest.raises(ToolInputError, match="Nowhere"):
        remember_correction(ctx, "column_aliases", "Nowhere", "allowances", document_id)


# ---------------------------------------------------------------------- memory: writing values
def test_a_confirmed_value_is_applied_as_a_verified_correction_and_remembered(client, ctx):
    document_id = add(client, "a.csv", samples.csv_bytes())
    message = remember_correction(ctx, "value_mappings", "Ahmed  Ali", "Ahmed A. Ali", document_id)
    assert "employee_name" in message

    name = next(f for f in fields_of(client, document_id) if f.field_name == "employee_name")
    assert name.is_corrected and name.corrected_value == "Ahmed A. Ali"
    with client.app.state.db.session() as session:
        assert session.scalar(select(FeedbackLoop.verified)) is True
    assert "Ahmed A. Ali" in check_memory(ctx, "value_mappings", "Ahmed Ali")


def test_a_non_number_for_an_amount_changes_nothing(client, ctx):
    document_id = add(client, "a.csv", samples.csv_bytes())
    with pytest.raises(ToolInputError, match="غير صالحة"):
        remember_correction(ctx, "value_mappings", "5300", "five thousand", document_id)
    assert not any(f.is_corrected for f in fields_of(client, document_id))


# ---------------------------------------------------------------------- payroll check and export
def test_the_payroll_check_reports_totals_and_arithmetic_by_code(settings, learning):
    drafts = [FieldDraft(record_index=0, field_name=name, value=value, confidence=0.9) for name, value in
              (("employee_name", "Ahmed Ali"), ("employee_id", "E001"), ("basic_salary", "5000"),
               ("allowances", "500"), ("deductions", "200"), ("net_salary", "9999"))]
    app = create_app(settings, extractor=FakeExtractor(drafts=drafts), learning=learning)
    with TestClient(app) as client:
        document_id = add(client, "a.csv", samples.csv_bytes())
        text = run_payroll_check(context_of(client), document_id)
    assert "السجلات: 1" in text and "net_salary = 9,999.00" in text
    assert "arithmetic" in text


def test_the_check_uses_approved_corrections(client, ctx):
    document_id = add(client, "a.csv", samples.csv_bytes())
    remember_correction(ctx, "value_mappings", "5300", "6000", document_id)
    assert "net_salary = 6,000.00" in run_payroll_check(ctx, document_id)


def test_export_writes_a_new_file_in_the_exports_folder_and_leaves_the_original(client, ctx):
    document_id = add(client, "a.csv", samples.csv_bytes())
    remember_correction(ctx, "value_mappings", "Ahmed Ali", "Ahmed A. Ali", document_id)
    originals = {p: p.read_bytes() for p in ctx.settings.storage_dir.iterdir() if p.is_file() and p.suffix == ".csv"}

    message = export_corrected_document(ctx, document_id)

    exported = list(ctx.exports_dir.iterdir())
    assert len(exported) == 1 and str(exported[0]) in message
    assert b"Ahmed A. Ali" in exported[0].read_bytes()
    assert all(p.read_bytes() == data for p, data in originals.items())


# ---------------------------------------------------------------------- the model stays local
@pytest.mark.parametrize("url", ["http://localhost:11434/v1", "http://127.0.0.1:11434/v1", "http://ollama:11434/v1",
                                 "http://192.168.1.20:11434/v1", "http://[::1]:11434/v1"])
def test_local_addresses_are_accepted(url):
    assert is_local_url(url)


@pytest.mark.parametrize("url", ["https://api.openai.com/v1", "https://openrouter.ai/api/v1", "http://8.8.8.8/v1", ""])
def test_remote_addresses_are_refused(url):
    assert not is_local_url(url)


def test_defaults_point_at_local_ollama_and_a_cloud_url_is_refused():
    config = local_model_config(Settings())
    assert (config.base_url, config.model, config.api_key) == ("http://localhost:11434/v1", "qwen2.5:7b", "ollama")
    assert "ollama" not in repr(config)
    with pytest.raises(RemoteModelRefused):
        local_model_config(Settings(llm_base_url="https://api.openai.com/v1", llm_model="gpt"))


def test_tracing_is_off():
    assert os.environ.get("OPENAI_AGENTS_DISABLE_TRACING") == "1"


def test_the_agent_has_the_tools_and_write_tools_need_approval():
    agent = build_agent(model=ScriptedModel([]))
    assert [t.name for t in agent.tools] == [t.name for t in ALL_TOOLS]
    assert [t.name for t in agent.tools if t.needs_approval] == ["remember_correction_tool",
                                                                 "export_corrected_document_tool"]
    assert "check_memory_tool" in INSTRUCTIONS and "باللغة العربية" in INSTRUCTIONS


def test_a_declined_export_writes_no_file(client, ctx):
    document_id = add(client, "a.csv", samples.csv_bytes())
    model = ScriptedModel([tool_call("export_corrected_document_tool", document_id=document_id), reply("أُلغي")])
    asked = []

    def approver(item):
        asked.append(item.name)
        return False

    assert asyncio.run(run_agent("صدّر الملف", ctx, approver, agent=build_agent(model))) == "أُلغي"
    assert asked == ["export_corrected_document_tool"]
    assert not ctx.exports_dir.exists() or not list(ctx.exports_dir.iterdir())


# ---------------------------------------------------------------------- a whole run, with a scripted model
class ScriptedModel(Model):
    """Answers with the given output items in order, as the local model would."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.calls = 0

    async def get_response(self, system_instructions, input, model_settings, tools, output_schema, handoffs, tracing,
                           *, previous_response_id=None, conversation_id=None, prompt=None):
        self.calls += 1
        return ModelResponse(output=[self.steps.pop(0)], usage=Usage(), response_id=None)

    def stream_response(self, *args, **kwargs):
        raise NotImplementedError


def tool_call(name: str, **arguments) -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(id="fc_1", call_id="call_1", name=name, arguments=json.dumps(arguments),
                                    type="function_call", status="completed")


def reply(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(id="msg_1", role="assistant", status="completed", type="message",
                                 content=[ResponseOutputText(text=text, type="output_text", annotations=[])])


def saving_run(client, ctx, approve) -> str:
    document_id = add(client, "a.csv", samples.csv_bytes())
    model = ScriptedModel([
        tool_call("remember_correction_tool", category="value_mappings", raw_value="Ahmed Ali",
                  canonical_value="Ahmed A. Ali", document_id=document_id),
        reply("تم"),
    ])
    asked = []

    def approver(item):
        asked.append(item.name)
        return approve

    answer = asyncio.run(run_agent("صحح الاسم", ctx, approver, agent=build_agent(model)))
    assert asked == ["remember_correction_tool"] and answer == "تم"
    return document_id


def test_a_declined_save_writes_nothing(client, ctx):
    document_id = saving_run(client, ctx, approve=False)
    assert not any(f.is_corrected for f in fields_of(client, document_id))


def test_an_approved_save_is_written(client, ctx):
    document_id = saving_run(client, ctx, approve=True)
    assert any(f.corrected_value == "Ahmed A. Ali" for f in fields_of(client, document_id))


def test_a_read_only_tool_runs_without_asking(client, ctx):
    document_id = add(client, "a.csv", samples.csv_bytes())
    model = ScriptedModel([tool_call("run_payroll_check_tool", document_id=document_id), reply("الكشف سليم")])

    def never(_item):
        raise AssertionError("a read-only tool must not ask")

    assert asyncio.run(run_agent("افحص", ctx, never, agent=build_agent(model))) == "الكشف سليم"
    assert model.calls == 2
