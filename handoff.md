# handoff.md

## 1) Goal
Build and maintain **HR Analysis** (with the **نظام YMG** governance module): a secure, interactive system that extracts, analyzes, corrects and re-exports data from PDF, Word and Excel/CSV documents, learns cumulatively from user corrections, and adds institutional case management (intake, audit trail, deadlines). The Arabic RTL interface is the primary one. The repo and technical name stay `smart-document-agent`.

Key objectives:
- **Core extraction**: deterministic extraction from PDF (ruled and unruled, PyMuPDF + pdfplumber), Excel/CSV (openpyxl/pandas), Word (python-docx) and OCR (Tesseract `ara+eng`).
- **Code-first, zero-leakage**: local arithmetic column mapping (`basic + allowances - deductions = net`), fuzzy header matching (RapidFuzz >= 82.0) and layout fingerprint caching; no external API calls by default.
- **Quality assurance**: arithmetic discrepancy (> 0.05), duplicate IDs, negative net, non-positive basic, 3-sigma outliers.
- **Governance & intake layer**: person registry (`PER-xxxx`, SHA-256 hashed national IDs), cases (`<DOMAIN>-<YEAR>-<SEQ>`) with status enums (`NEW`, `ANL`, `WAI`, `RDY`, `CLS`, `HLD`), append-only events (`EV-xxx`, Rule 7), 3-way intake routing (`NO_MATCH`, `SIMILAR_FOUND`, `SAME_PERSON_NEW_TOPIC`), statutory deadline monitoring (<= 5 business days flags P1).
- **Security & data sovereignty**: PDPL compliance, air-gapped readiness, local storage, strict `X-API-Key`.
- **Naming rule (latest decision)**: the overall project name is **HR Analysis** (`HR Analysis — تحليل الموارد البشرية`), and the governance/intake module is **نظام YMG**. No personal name or university name appears anywhere in the dashboard or product; any institution name is added only inside exported/outgoing files later if needed.
- **Future**: hierarchical multi-agent team (Executive Director + Intake, Audit, Drafting agents).

---

## 2) Current State
- **Branch / commit**: `main`. Steps 1-5 are committed locally in four commits (`02953cd` infra, `6c04ba2` backend policy/OCR, `22eaa12` learning/drafts, `cbcc2a9` review UI) on top of `9ce4153`; Step 6 (below) and the docs are committed after them. **Nothing was pushed.** `samples/` (four payroll sample files, csv/docx/pdf/xlsx, for manual tests) is git-ignored. The live Streamlit Cloud site does not have Steps 1-6.
- **Tests**: `cd backend && python -m pytest` gives **514 passed** (baseline was 276 before Step 1). Streamlit and Node are used by some tests (AppTest, n8n code nodes); Docker and n8n are NOT installed on the dev machine, so the compose networks and the n8n workflow import were never run.
- **Live site**: `https://smart-document-agent-k9.streamlit.app` (Streamlit Community Cloud, auto-redeploys on push). **Not yet re-checked after the push**; the last screenshots from the live site still showed the old name because the rename had not been pushed yet. If the old name persists after ~10 minutes: Manage app -> Reboot.
- **Verified locally** (Playwright against `streamlit run streamlit_app.py`): title and sidebar read "نظام YMG" / "نظام YMG للإدارة"; collapsed sidebar no longer overlaps the page; the `>>` toggle reopens it; the governance page loads at `/YMG`.
- **Secrets**: Streamlit Cloud has `API_KEY` and `TABLE_EXTRACTION = "1"` set (deterministic mode). The key value is deliberately not recorded here. For local runs set `API_KEY` yourself (see `.env.example`).
- **Security documentation**: `SECURITY_AND_DATA_PRIVACY_AR.md` (addressed to "إدارة YMG").
- **Intentionally unchanged internal identifiers** (user confirmed this is fine): API routes `/yahya` and `/api/v1/yahya`, `backend/api/v1/yahya_system.py`, `YahyaHierarchyOut`, `frontend/views/3_Yahya_Intake.py`, `YAHYA_TITLE` / `YAHYA_CAPTION` string keys, `YAHYA_BACKEND_URL`, docker network `yahya_internal`, n8n file names and tags. Test fixture person "د. يحيى بن محمد الغامدي" is a fictitious employee, not the system name.

---

## 3) Active Files
- `frontend/utils/strings.py`: all UI text; `APP_TITLE = "HR Analysis — تحليل الموارد البشرية"`, `YAHYA_TITLE = "نظام YMG"`.
- `frontend/app.py`: navigation (`url_path="YMG"`) and `importlib.reload(strings)` so hot-reloads pick up string edits immediately.
- `frontend/utils/rtl.py`: RTL + fonts CSS; contains the collapsed-sidebar fix (`[data-collapsed="true"]` hidden).
- `frontend/views/3_Yahya_Intake.py`: three-tab governance UI; download files are `ymg_system_audit_*.md` / `ymg_system_sync_*.json`.
- `frontend/utils/api_client.py`: HTTP client and auto-started FastAPI thread for standalone/cloud.
- `streamlit_app.py`, `packages.txt`, root `views/`: Streamlit Cloud entrypoint, system packages (Tesseract, Poppler) and view proxies.
- `backend/main.py`: FastAPI app (title "HR Analysis"), router mounting.
- `backend/api/v1/yahya_system.py`: governance API; Markdown export heading `# سجل نظام YMG`, JSON `system: "YMG System"`.
- `backend/services/intake_matcher.py`: intake evaluation, RapidFuzz matching, business-day calculation.
- `backend/api/v1/documents.py`, `backend/document_processing/*`: ingestion, extraction, Rule 7 event logging.
- `backend/tests/test_yahya_system.py`, `backend/tests/test_documents_api.py`: tests asserting the new export heading.
- `n8n/workflows/yahya-auto-intake.json`, `yahya-sla-cron.json`: automations (display names now "YMG ...").
- `SECURITY_AND_DATA_PRIVACY_AR.md`, `README.md`, `blueprint.md`, `AGENTS.md`: documentation carrying the YMG name.

---

## 4) Changes Made
1. **Rename to YMG (visible names only)**: UI titles, FastAPI title, export headings and file names, docstrings and comments, n8n workflow names and the SLA alert title, `README.md`, `blueprint.md`, `AGENTS.md`, this file.
2. **University name removed**: all "جامعة الطائف" / "Taif University HR" text deleted from code, tests, UI and docs; "الجامعة" wording replaced by "الإدارة".
3. **Person name in security doc**: "الأستاذ يحيى" replaced by "إدارة YMG".
4. **Tests updated** to match the new Markdown heading and sample text; full suite green.
5. **Page URL**: governance page path changed from `/Yahya_Intake` to `/YMG` (old bookmarks to that path will not resolve).
6. **RTL sidebar bug fixed**: in RTL, Streamlit slides a collapsed sidebar to the left, i.e. into the page, so its icons floated over the title. Added a CSS rule in `rtl.py` hiding the sidebar when `data-collapsed="true"`.
7. **Committed and pushed** everything as `c9aae28` to `origin/main`.

Earlier work (still in place): cloud deployment (`streamlit_app.py`, `packages.txt`, view proxies, `st.secrets` -> env loading), git remote setup, the Arabic security/privacy document, and the hierarchical multi-agent blueprint.

### Steps 1-5 (hardening, all uncommitted; decisions are logged in `blueprint.md` section 17)
1. **Policy gate + dedup + event stamping**: `backend/services/policy_gate.py` (`POLICY_VERSION = "1.0.0"`; Green only if NO_MATCH, confidence >= 0.95, no payroll warnings, PAY/COR, amount <= 50000, no P1, no OCR doubt; everything else `human_review`). SHA-256 upload dedup (200 + `duplicate: true`). Every `EV-xxx` carries `actor`, `document_id`, `policy_version` via `new_case_event`.
2. **OCR**: deterministic preprocessing, optional local vision model (`VLM_MODEL` through `LLM_BASE_URL`) for pages under 0.80, `<document>` prompt-injection isolation, field confidence capped by OCR confidence, `ocr_confidence < 0.95` sets `review_flag` and forces `human_review`.
3. **Verified, domain-scoped learning + closed-case RAG + draft assistant**: Chroma queries filter `verified` and `domain` inside the query; national IDs never reach vectors/logs/prompts (`services/privacy.py`); `closed_cases` collection (`feedback_loop/case_precedents.py`, `services/precedents.py`); `POST /drafts/generate` (`agents/draft_assistant.py`, `api/v1/drafts.py`) is read-only (session blocked from flushing), action chosen by rule, citations filtered to retrieved precedents, template fallback without the model.
4. **Thin n8n + air-gap**: workflows only trigger and route on `PolicyDecision.path`; `yahya_internal` network is `internal: true`, `ollama` and `backend` have no egress and no published port; `docker-compose.setup.yml` opens egress once for `ollama pull` and publishes the backend on 127.0.0.1:8000 for debugging; embedding model baked into the backend image; telemetry off.
5. **Human review UI**: `frontend/components/review_panel.py`, new SLA tab, `generate_draft` / `approve_draft` in `api_client.py`; approvals are append-only events with `actor="human"` and `policy_version`.

---

### Step 6 (decisions of 2026-12-07, logged in `blueprint.md` section 17)
1. **Close endpoint**: `POST /yahya/cases/{id}/close` (`{reason, actor, document_id?}`) sets `CLS` + `close_reason`, appends a stamped `STATUS_CHANGE` event and indexes the case into `closed_cases` at once (an index failure never undoes the close). Already closed gives 409.
2. **Backfill**: `CorrectionStore.backfill_domain("PAY")`, run once by hand with `cd backend && python -m feedback_loop.backfill_domain [DOMAIN]` (not at startup). Run it on any existing `storage/chroma` before relying on learning.
3. **Request correction without a case**: opens a case in `WAI` from the intake (`CaseCreateRequest.status` accepts only `NEW`/`WAI`). The old manual "Commit Case" form is hidden whenever the review panel shows.
4. **Policy 1.1.0**: extraction confidence gate lowered 0.95 -> **0.90** (`CONFIDENCE_MIN`); OCR doubt keeps its own 0.95 (`OCR_CONFIDENCE_MIN`); `payroll_warnings == 0` unchanged. Pages re-read by the vision model set `review_flag` and the reason `ocr:vlm_reread`, so they always go to `human_review`.

---

## 5) Failed Attempts
1. **Sidebar CSS via a normal click in the test browser**: Playwright could not click the sidebar collapse button because Streamlit shows it only on hover. Worked around by triggering the button's click through the page; not a product issue.
2. **Console 404s on `/YMG/_stcore/health` and `/host-config`**: appear only when opening `/YMG` directly as the first request; the page then works. Seen before with the old path, so left alone.
3. **Broad cleanup command denied**: one combined command (wildcard `taskkill` + `rm -rf`) was blocked by the permission classifier. Redone narrowly: stopped only the three Streamlit processes started for testing and removed only the empty local `storage/app.db*` that the test run created.
4. **Earlier (cloud setup)**:
   - `git ls-remote` failed with "Repository not found": repo was Private and no token was configured; resolved by making it Public.
   - `StreamlitPageNotFoundError: '1_Document_Details.py'`: cloud resolves `st.Page` from the repo root; fixed with root `views/` proxies and dual-path detection in `frontend/app.py`.
   - Backend thread ignored `st.secrets` (LLM settings): fixed by copying secrets to `os.environ` and calling `load_settings(env)`.

---

## 6) Next Steps
1. **Confirm the deployment**: open the live site, hard-refresh (Ctrl+F5), and check the title, sidebar entry, `/YMG` page and sidebar collapse/expand. Reboot the app from Manage app if the old name persists.
2. **Optional deeper rename** (only if wanted later): API routes to `/ymg`, file/class/env names, n8n files and docker network. Requires updating n8n workflows, `api_client.py`, tests and anything that calls `/yahya`.
3. **Add the institution name where needed**: put it only inside the documents that will be sent out, not in the product.
4. **Field discovery meeting with YMG management**: run the structured interview (intake criteria, rejection rules, financial validation rules, output templates, escalation triggers) and collect real sample documents.
5. **End-to-end validation with real files** to calibrate extraction accuracy, fuzzy header thresholds and statutory deadline calculations.
6. **Multi-agent layer**: define the Executive Orchestrator, Intake Triage, Audit Compliance and Drafting/Reporting agents, with a persisted workflow graph and human approval checkpoints.
7. **Agent trace UI** in Streamlit: step-by-step progress, extracted evidence and one-click approval.

---

## 7) Open items
Resolved on 2026-12-07 (see Step 6): payroll confidence vs gate (gate now 0.90), vision-model pages (always reviewed), `samples/` (git-ignored), request correction without a case (opens `WAI`), hiding the old commit button, the close endpoint, backfill of old corrections, committing Steps 1-5.

1. **Not pushed, not deployed**: decide when to push; the live Streamlit Cloud app cannot reach the air-gapped stack anyway.
2. **Tesseract, the local LLM/VLM, Docker and n8n were never run for real** (not installed locally). OCR thresholds, the 0.90 gate and the VLM review rule are untested on real scans and need calibration with real documents.
3. **No reopen path**: the hierarchy-search tab now has a "close case" form (reason + button, `actor="human"`), but a closed case cannot be reopened. Decide whether it may be (it would then leave the precedent index on the next sync).
4. **Human-review queue** is only the n8n execution output; no queue store or local notifier exists.
5. **Precedent distance threshold** (`DRAFT_MAX_DISTANCE=0.75`) was a guess; a payroll sheet matched a housing-allowance case in the live check. Calibrate with real cases.
6. **Backfill must be run once** on any existing Chroma store (command in Step 6).
7. **Routes still named `/yahya`** and related internal identifiers (see section 2) were left on purpose.
