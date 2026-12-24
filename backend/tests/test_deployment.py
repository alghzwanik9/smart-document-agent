"""Step 4: the n8n workflows stay a thin trigger + router, and the Docker stack stays air-gapped by default.

These read the files of the repository (no Docker, no n8n needed); the JavaScript of the two code nodes is run with
Node when it is installed.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / "n8n" / "workflows"
INTAKE = "yahya-auto-intake"
SLA = "yahya-sla-cron"
BACKEND_URL = "($env.YAHYA_BACKEND_URL || 'http://backend:8000')"


def load(name: str) -> dict:
    return json.loads((WORKFLOWS / f"{name}.json").read_text(encoding="utf-8"))


def by_name(workflow: dict) -> dict[str, dict]:
    return {node["name"]: node for node in workflow["nodes"]}


def targets(workflow: dict, source: str) -> list[list[str]]:
    """The nodes each output of `source` leads to."""
    return [[link["node"] for link in output] for output in workflow["connections"].get(source, {}).get("main", [])]


def reachable(workflow: dict, start: str) -> set[str]:
    seen, queue = set(), [start]
    while queue:
        for output in targets(workflow, queue.pop()):
            for name in output:
                if name not in seen:
                    seen.add(name)
                    queue.append(name)
    return seen


def http_nodes(workflow: dict) -> list[dict]:
    return [n for n in workflow["nodes"] if n["type"] == "n8n-nodes-base.httpRequest"]


def route(node: dict) -> str:
    """The path an HTTP node calls, e.g. '/api/v1/drafts/generate'."""
    url = node["parameters"]["url"]
    assert BACKEND_URL in url, f"{node['name']} must call the backend through YAHYA_BACKEND_URL"
    return url


# ---------------------------------------------------------------------- the files are valid
@pytest.mark.parametrize("name", [INTAKE, SLA])
def test_the_workflow_is_valid_json_with_consistent_nodes_and_links(name):
    workflow = load(name)
    names = [n["name"] for n in workflow["nodes"]]
    assert len(names) == len(set(names)) and len({n["id"] for n in workflow["nodes"]}) == len(names)
    for source, outputs in workflow["connections"].items():
        assert source in names
        for output in outputs["main"]:
            assert all(link["node"] in names for link in output)
    assert workflow["active"] is False                      # imported inactive: a person switches it on
    assert workflow["settings"]["timezone"] == "Asia/Riyadh"


def test_every_workflow_file_in_the_folder_is_covered():
    assert sorted(p.stem for p in WORKFLOWS.glob("*.json")) == sorted([INTAKE, SLA])


@pytest.mark.parametrize("name", [INTAKE, SLA])
def test_n8n_only_ever_calls_the_backend(name):
    workflow = load(name)
    text = (WORKFLOWS / f"{name}.json").read_text(encoding="utf-8")
    assert set(re.findall(r"https?://([A-Za-z0-9.\-]+)", text)) == {"backend"}
    assert all(BACKEND_URL in route(n) for n in http_nodes(workflow))
    assert "ollama" not in text.lower() and "11434" not in text


# ---------------------------------------------------------------------- auto intake: trigger + router, no decision logic
def test_intake_starts_from_the_inbox_and_uploads_with_auto_intake():
    workflow = load(INTAKE)
    nodes = by_name(workflow)
    assert nodes["Watch Local Inbox"]["type"] == "n8n-nodes-base.localFileTrigger"
    assert nodes["Watch Local Inbox"]["parameters"]["path"] == "/data/inbox"
    upload = nodes["Upload Document (auto_intake=true)"]["parameters"]
    assert upload["method"] == "POST" and upload["url"].endswith("/api/v1/documents/upload?auto_intake=true' }}")
    assert reachable(workflow, "Watch Local Inbox") >= {"Read File Binary", "Upload Document (auto_intake=true)"}


def test_intake_registers_a_case_with_the_hash_of_the_national_id_never_the_digits():
    """The intake draft carries only the sha256 of the ID, so the case body forwards that and nothing else of it."""
    text = json.dumps(load(INTAKE), ensure_ascii=False)
    assert "$json.national_id_hash" in text
    assert "$json.national_id," not in text and "$json.national_id " not in text


def test_intake_holds_no_policy_of_its_own():
    """The gate lives in the backend: n8n reads `policy.path` and nothing else about the decision."""
    workflow = load(INTAKE)
    text = json.dumps(workflow, ensure_ascii=False)
    for rule in ("0.95", "NO_MATCH", "SIMILAR_FOUND", "50000", "'PAY'", "'COR'", "'LEG'", "suggested_priority !== 'P1'"):
        assert rule not in text, f"{rule} is a policy rule and belongs to the backend"
    conditions = {n["name"]: n["parameters"]["conditions"]["conditions"][0]["leftValue"]
                  for n in workflow["nodes"] if n["type"] == "n8n-nodes-base.if"}
    assert conditions["PolicyDecision.path == auto_register?"] == "={{ $json.policy?.path }}"
    assert set(conditions) == {"Already Uploaded?", "Is Completed?", "Is Failed?", "Max Poll Attempts Reached?",
                               "PolicyDecision.path == auto_register?"}


def test_only_the_auto_register_path_can_create_a_case():
    workflow = load(INTAKE)
    nodes = by_name(workflow)
    gate = "PolicyDecision.path == auto_register?"
    gate_node = nodes[gate]["parameters"]["conditions"]["conditions"][0]
    assert gate_node["rightValue"] == "auto_register" and gate_node["operator"]["operation"] == "equals"
    on_true, on_false = targets(workflow, gate)
    assert on_true == ["Auto-Register Case (actor=agent)"]
    assert on_false == ["Draft for Reviewer (never commits)"]
    case_nodes = [n["name"] for n in http_nodes(workflow) if "/yahya/cases" in n["parameters"]["url"]]
    assert case_nodes == ["Auto-Register Case (actor=agent)"]
    for branch in ("Draft for Reviewer (never commits)", "Human Review Queue", "Queue: Extraction Failed or Timed Out",
                   "Skip Duplicate"):
        assert "Auto-Register Case (actor=agent)" not in reachable(workflow, branch) | {branch}
    assert targets(workflow, "Is Failed?")[0] == ["Queue: Extraction Failed or Timed Out"]
    assert targets(workflow, "Max Poll Attempts Reached?")[0] == ["Queue: Extraction Failed or Timed Out"]


def test_the_auto_registered_case_is_stamped_by_the_agent_with_the_policy_version():
    body = by_name(load(INTAKE))["Auto-Register Case (actor=agent)"]["parameters"]
    assert body["method"] == "POST" and body["url"].endswith("/api/v1/yahya/cases' }}")
    assert '"actor": "agent"' in body["jsonBody"]
    assert '"policy_version": $json.policy.policy_version' in body["jsonBody"]
    assert '"document_id": $json.document_id' in body["jsonBody"]


def test_a_reviewed_document_gets_a_draft_and_lands_in_the_review_queue_without_a_commit():
    workflow = load(INTAKE)
    nodes = by_name(workflow)
    draft = nodes["Draft for Reviewer (never commits)"]
    assert draft["parameters"]["method"] == "POST" and draft["parameters"]["url"].endswith("/api/v1/drafts/generate' }}")
    assert draft["parameters"]["jsonBody"] == "={{ { \"document_id\": $json.document_id } }}"
    assert draft["onError"] == "continueRegularOutput"      # a model that is down must not lose the review alert
    assert targets(workflow, "Draft for Reviewer (never commits)") == [["Human Review Queue"]]
    assert targets(workflow, "Human Review Queue") == [] and targets(workflow, "Queue: Extraction Failed or Timed Out") == []
    queue = {a["name"]: a for a in nodes["Human Review Queue"]["parameters"]["assignments"]["assignments"]}
    assert queue["review_status"]["value"] == "HOLD_FOR_HUMAN_REVIEW" and queue["auto_committed"]["value"] is False
    assert {"recommended_action", "review_brief_ar", "draft_response_ar", "cited_case_ids", "alert_ar"} <= set(queue)


def test_the_only_writes_n8n_makes_are_the_upload_the_case_and_the_draft():
    posts = {n["name"]: n["parameters"]["url"].split("+ ", 1)[1] for n in http_nodes(load(INTAKE))
             if n["parameters"]["method"] != "GET"}
    assert len(posts) == 3
    assert [p for p in posts.values() if "upload" in p] and [p for p in posts.values() if "drafts/generate" in p]
    assert all(n["parameters"]["method"] in ("GET", "POST") for n in http_nodes(load(INTAKE)))


def test_an_upload_the_backend_already_knows_is_skipped_not_registered_twice():
    workflow = load(INTAKE)
    assert targets(workflow, "Already Uploaded?") == [["Skip Duplicate"], ["Wait Processing"]]
    assert by_name(workflow)["Already Uploaded?"]["parameters"]["conditions"]["conditions"][0]["leftValue"] == \
        "={{ $json.duplicate === true }}"


# ---------------------------------------------------------------------- SLA cron
def test_the_sla_cron_runs_sunday_to_thursday_at_eight_and_asks_for_alerts_within_two_days():
    workflow = load(SLA)
    nodes = by_name(workflow)
    assert nodes["Morning Schedule (Sun-Thu 08:00)"]["parameters"]["rule"]["interval"][0]["expression"] == "0 8 * * 0-4"
    fetch = nodes["Fetch P1 SLA Alerts"]["parameters"]
    assert fetch["method"] == "GET" and fetch["url"].endswith("/api/v1/yahya/cases/sla-alerts?max_days=2' }}")
    assert nodes["Fetch P1 SLA Alerts"]["alwaysOutputData"] is True       # an empty list must still reach the IF


def test_the_sla_cron_drafts_for_p1_alerts_only_and_never_writes():
    workflow = load(SLA)
    nodes = by_name(workflow)
    draft = nodes["Draft for P1 Alert (never commits)"]
    assert draft["parameters"]["url"].endswith("/api/v1/drafts/generate' }}")
    assert draft["parameters"]["jsonBody"] == "={{ { \"case_id\": $json.case_id } }}" and draft["onError"] == "continueRegularOutput"
    assert "computed_priority === 'P1'" in nodes["Select P1 Alerts"]["parameters"]["jsCode"]
    assert {n["parameters"]["url"].rsplit("+ ", 1)[1] for n in http_nodes(workflow)} == \
        {"'/api/v1/yahya/cases/sla-alerts?max_days=2' }}", "'/api/v1/drafts/generate' }}"}
    assert all(n["parameters"]["method"] in ("GET", "POST") for n in http_nodes(workflow))
    assert targets(workflow, "Draft for P1 Alert (never commits)") == [["Format P1 Alert Digest"]]
    assert targets(workflow, "Any P1 To Draft?")[1] == ["Format P1 Alert Digest"]      # no P1: the digest still goes out


# ---------------------------------------------------------------------- the code nodes, run for real
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")


def run_js(code: str, inputs: list, named: dict, env: dict | None = None) -> list:
    harness = (
        "const [code, input, named, env] = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
        "const wrap = items => items.map(json => ({ json }));\n"
        "const $input = { all: () => wrap(input) };\n"
        "const $ = name => ({ all: () => wrap(named[name]) });\n"
        "const out = new Function('$input', '$', '$env', code)($input, $, env);\n"
        "console.log(JSON.stringify(out));"
    )
    done = subprocess.run(["node", "-e", harness], input=json.dumps([code, inputs, named, env or {}]),
                          capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(done.stdout)


def code_of(name: str) -> str:
    return by_name(load(SLA))[name]["parameters"]["jsCode"]


def alert(case_id, computed="P1", days=1):
    return {"case_id": case_id, "subject": f"موضوع {case_id}", "computed_priority": computed, "business_days_remaining": days}


@needs_node
def test_select_sends_only_p1_alerts_capped_and_always_returns_something():
    select = code_of("Select P1 Alerts")
    many = [alert(f"PAY-2026-{n:03d}") for n in range(15)] + [alert("PAY-2026-900", "P2", 2)]
    picked = run_js(select, many, {})
    assert len(picked) == 10 and all(i["json"] == {"case_id": i["json"]["case_id"], "skip": False} for i in picked)
    assert "PAY-2026-900" not in json.dumps(picked)
    assert run_js(select, [alert("PAY-2026-900", "P2", 2)], {}) == [{"json": {"skip": True}}]
    assert run_js(select, many, {}, {"YAHYA_SLA_DRAFTS": "0"}) == [{"json": {"skip": True}}]


@needs_node
def test_the_digest_is_arabic_lists_every_alert_and_adds_the_drafts_that_arrived():
    digest = code_of("Format P1 Alert Digest")
    alerts = [alert("PAY-2026-001"), alert("LEG-2026-002"), alert("PAY-2026-003", "P2", 2)]
    named = {"Fetch P1 SLA Alerts": alerts, "Select P1 Alerts": [{"case_id": "PAY-2026-001", "skip": False},
                                                                 {"case_id": "LEG-2026-002", "skip": False}]}
    drafts = [{"recommended_action": "link_existing", "review_brief_ar": "ملخص أول", "draft_response_ar": "رد", "cited_case_ids": []},
              {"error": "model down"}]            # the second draft failed: its alert is listed without one
    out = run_js(digest, drafts, named)[0]["json"]
    assert out["total_alerts"] == 3 and out["p1_count"] == 2 and out["drafted_count"] == 1
    text = out["summary_text"]
    assert "المتبقي: 1 يوم عمل" in text and "PAY-2026-001" in text and "LEG-2026-002" in text and "PAY-2026-003" in text
    assert "الإجراء المقترح: ربط بمعاملة قائمة" in text and "ملخص أول" in text and "لم يُنفَّذ أي إجراء" in text
    assert text.count("الإجراء المقترح") == 1
    assert out["alert_title"].startswith("تنبيه المهل النظامية")


@needs_node
def test_the_digest_still_goes_out_when_no_draft_was_asked_for():
    digest = code_of("Format P1 Alert Digest")
    named = {"Fetch P1 SLA Alerts": [alert("PAY-2026-001")], "Select P1 Alerts": [{"skip": True}]}
    out = run_js(digest, [{"skip": True}], named)[0]["json"]
    assert out["total_alerts"] == 1 and out["drafted_count"] == 0 and "الإجراء المقترح" not in out["summary_text"]


# ---------------------------------------------------------------------- Docker: internal network, no cloud by default
def compose(name="docker-compose.yml") -> dict:
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def networks_of(service: dict) -> set[str]:
    nets = service.get("networks", [])
    return set(nets if isinstance(nets, list) else nets)


def test_the_four_services_talk_over_the_internal_bridge_which_has_no_way_out():
    stack = compose()
    assert {"ollama", "backend", "frontend", "n8n"} <= set(stack["services"])
    assert stack["networks"]["yahya_internal"] == {"driver": "bridge", "internal": True}
    assert "internal" not in stack["networks"]["yahya_edge"]
    for name, service in stack["services"].items():
        assert "yahya_internal" in networks_of(service), name
        assert "network_mode" not in service and "extra_hosts" not in service, name


def test_the_services_that_read_documents_have_no_egress_and_no_published_port():
    services = compose()["services"]
    for name in ("ollama", "backend"):
        assert networks_of(services[name]) == {"yahya_internal"}, name
        assert "ports" not in services[name], name


def test_only_the_two_user_interfaces_publish_a_port_and_both_only_on_loopback():
    services = compose()["services"]
    assert {n for n, s in services.items() if "ports" in s} == {"frontend", "n8n"}
    assert services["frontend"]["ports"] == ["127.0.0.1:8501:8501"]
    assert services["n8n"]["ports"] == ["127.0.0.1:5678:5678"]
    for name in ("frontend", "n8n"):
        assert networks_of(services[name]) == {"yahya_internal", "yahya_edge"}


def test_the_llm_is_the_local_ollama_by_default_and_every_url_is_internal():
    stack = compose()
    default = re.fullmatch(r"\$\{LLM_BASE_URL:-(.+)\}", stack["services"]["backend"]["environment"]["LLM_BASE_URL"])
    assert default and default.group(1) == "http://ollama:11434/v1"
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert set(re.findall(r"https?://([A-Za-z0-9.\-]+)", text)) <= {"ollama", "backend"}
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^LLM_BASE_URL=http://ollama:11434/v1$", example, re.MULTILINE)


def test_n8n_reaches_only_the_backend():
    n8n = compose()["services"]["n8n"]
    env = n8n["environment"]
    assert env["YAHYA_BACKEND_URL"] == "http://backend:8000"
    assert "OLLAMA_BASE_URL" not in env and "ollama" not in n8n.get("depends_on", [])
    for flag in ("N8N_DIAGNOSTICS_ENABLED", "N8N_VERSION_NOTIFICATIONS_ENABLED", "N8N_TEMPLATES_ENABLED"):
        assert env[flag] == "false"


def test_usage_statistics_are_switched_off_everywhere():
    services = compose()["services"]
    assert services["backend"]["environment"]["ANONYMIZED_TELEMETRY"] == "False"
    assert services["frontend"]["environment"]["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] == "false"
    backend_main = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    assert '"ANONYMIZED_TELEMETRY", "False"' in backend_main
    assert '"OPENAI_AGENTS_DISABLE_TRACING", "1"' in backend_main
    frontend_app = (ROOT / "frontend" / "app.py").read_text(encoding="utf-8")
    assert '"STREAMLIT_BROWSER_GATHER_USAGE_STATS", "false"' in frontend_app
    assert "gatherUsageStats = false" in (ROOT / "frontend" / ".streamlit" / "config.toml").read_text(encoding="utf-8")
    for source in ("feedback_loop/chroma_db.py", "feedback_loop/case_precedents.py"):
        assert "anonymized_telemetry=False" in (ROOT / "backend" / source).read_text(encoding="utf-8")


def test_the_embedding_model_is_baked_into_the_backend_image():
    assert "DefaultEmbeddingFunction()" in (ROOT / "Dockerfile.backend").read_text(encoding="utf-8")


def test_the_setup_file_only_opens_what_a_one_time_download_needs():
    setup = compose("docker-compose.setup.yml")["services"]
    assert set(setup) == {"ollama", "backend"}
    assert networks_of(setup["ollama"]) == {"yahya_internal", "yahya_edge"} and "ports" not in setup["ollama"]
    assert setup["backend"]["ports"] == ["127.0.0.1:8000:8000"]
    assert not any(key in setup[name] for name in setup for key in ("environment", "env_file", "image", "build"))
