# handoff.md

## 1) Goal
Build and maintain **HR Analysis** (with the **نظام YMG** governance module): a secure, interactive system that extracts, analyzes, corrects and re-exports data from PDF, Word and Excel/CSV documents, learns cumulatively from user corrections, and adds institutional case management (intake, audit trail, deadlines). The Arabic RTL interface is the primary one. The repo and technical name stay `smart-document-agent`. Full spec and decision log: `blueprint.md` (decisions in section 17).

Key objectives:
- **Core extraction**: deterministic extraction from PDF (PyMuPDF + pdfplumber), Excel/CSV (openpyxl/pandas), Word (python-docx) and OCR (Tesseract `ara+eng`).
- **Code-first, zero-leakage**: local arithmetic column mapping (`basic + allowances - deductions = net`), fuzzy header matching (RapidFuzz >= 82.0), layout fingerprint caching; no external API calls by default.
- **Quality assurance**: arithmetic discrepancy (> 0.05), duplicate IDs, negative net, non-positive basic, 3-sigma outliers.
- **Governance and intake**: person registry (`PER-xxxx`, SHA-256 hashed national IDs), cases (`<DOMAIN>-<YEAR>-<SEQ>`) with statuses `NEW`, `ANL`, `WAI`, `RDY`, `CLS`, `HLD`, append-only events (`EV-xxx`), 3-way intake routing, statutory deadlines (<= 5 business days flags P1).
- **Policy gate + human review**: a deterministic gate decides `auto_register` or `human_review`; a person approves with a draft assistant; every event is stamped with `actor`, `document_id`, `policy_version`.
- **Security and data sovereignty**: PDPL, air-gapped readiness (local models, no egress), strict `X-API-Key`, national IDs never reach vectors, logs or prompts.
- **Naming rule**: project name **HR Analysis**, governance module **نظام YMG**. No personal or university name in the product; any institution name is added only inside outgoing files.
- **Future**: hierarchical multi-agent team (Executive Director + Intake, Audit, Drafting agents).

---

## 2) Current State
- **Branch / commit**: `main` is pushed and clean after the Step 7 push (see `git log`). `samples/` (four payroll sample files for manual tests) is git-ignored.
- **Tests**: `cd backend && python -m pytest` gives **542 passed** (baseline was 276). Streamlit (AppTest) and Node (n8n code nodes) are used by some tests. Docker, n8n, Tesseract and the local LLM/VLM are NOT installed on the dev machine, so the compose networks, the n8n import, real OCR and the model calls were never run.
- **Policy gate**: `POLICY_VERSION = "1.1.0"`. Green path only if `NO_MATCH`, extraction confidence >= **0.90**, no payroll warnings, domain PAY/COR, amount <= 50000, no P1, no OCR doubt (OCR confidence >= 0.95), no page re-read by the vision model. Everything else is `human_review`.
- **Live site**: `https://smart-document-agent-k9.streamlit.app` (auto-redeploys on push). **Not re-checked after the last push.** If the old name or old pages persist after ~10 minutes: Manage app -> Reboot. The cloud app cannot reach the air-gapped stack anyway.
- **Secrets**: Streamlit Cloud has `API_KEY` and `TABLE_EXTRACTION = "1"`. The key value is not recorded here. For local runs set `API_KEY` (see `.env.example`).
- **Intentionally unchanged internal identifiers** (user confirmed): API routes `/yahya` and `/api/v1/yahya`, `backend/api/v1/yahya_system.py`, `YahyaHierarchyOut`, `frontend/views/3_Yahya_Intake.py`, `YAHYA_TITLE` / `YAHYA_CAPTION`, `YAHYA_BACKEND_URL`, docker network `yahya_internal`, n8n file names and tags. The fixture person "د. يحيى بن محمد الغامدي" is fictitious.
- **Pending one-off action**: run the correction backfill on any existing Chroma store: `cd backend && python -m feedback_loop.backfill_domain` (default domain PAY).

---

## 3) Active Files
- `backend/services/policy_gate.py`: pure gate (`CONFIDENCE_MIN = 0.90`, `OCR_CONFIDENCE_MIN = 0.95`, reasons `ocr:below_threshold`, `ocr:vlm_reread`).
- `backend/api/v1/yahya_system.py`: governance API incl. `POST /yahya/cases/{id}/close`, `POST /yahya/cases/{id}/reopen` and `GET /yahya/review-queue`; `backend/services/intake_matcher.py`: matching, business days, `new_case_event`.
- `backend/api/v1/documents.py`, `backend/document_processing/*`: ingestion, SHA-256 dedup, OCR preprocessing and vision-model fallback, extraction.
- `backend/api/v1/drafts.py`, `backend/agents/draft_assistant.py`: read-only draft assistant (`POST /drafts/generate`).
- `backend/feedback_loop/chroma_db.py` (verified, domain-scoped corrections, `backfill_domain`), `backfill_domain.py`, `case_precedents.py` and `backend/services/precedents.py` (closed-case RAG), `backend/services/privacy.py`.
- `backend/core/schemas.py`, `config.py`, `database/models.py`: schemas (`CaseCloseRequest`, `CaseReopenRequest`, `ReviewQueueItemOut`, `CaseCreateRequest.status`), settings, SQLAlchemy models.
- `frontend/views/3_Yahya_Intake.py`: governance UI (intake, review queue, SLA, hierarchy search with the close/reopen form, export); `frontend/components/review_panel.py`: human-review panel.
- `frontend/utils/api_client.py` (`generate_draft`, `approve_draft`, `close_case`, `reopen_case`, `get_review_queue`), `strings.py` (all Arabic text), `rtl.py`, `frontend/app.py`.
- `streamlit_app.py`, `packages.txt`, root `views/`: Streamlit Cloud entrypoint and proxies.
- `docker-compose.yml`, `docker-compose.setup.yml`, `Dockerfile.backend`, `n8n/workflows/yahya-auto-intake.json`, `yahya-sla-cron.json`: air-gapped stack and thin automations.
- Tests: `backend/tests/test_case_lifecycle.py`, `test_policy_gate.py`, `test_ocr_pipeline.py`, `test_ocr_review.py`, `test_drafts.py`, `test_review_ui.py`, `test_deployment.py`, `test_documents_api.py`.
- Docs: `blueprint.md`, `README.md`, `SECURITY_AND_DATA_PRIVACY_AR.md`, `AGENTS.md`.

---

## 4) Changes Made
Earlier: cloud deployment, Arabic security document, rename to HR Analysis / YMG, university and personal names removed, `/YMG` page URL, RTL collapsed-sidebar fix.

Hardening, Steps 1-5 (four local commits, pushed):
1. **Policy gate, dedup, event stamping**: SHA-256 upload dedup (200 + `duplicate: true`); every `EV-xxx` carries `actor`, `document_id`, `policy_version`.
2. **OCR**: deterministic preprocessing, optional local vision model (`VLM_MODEL` behind `LLM_BASE_URL`) for pages under 0.80, prompt-injection isolation, field confidence capped by OCR confidence, `review_flag`.
3. **Learning and drafts**: verified, domain-scoped corrections; `closed_cases` RAG; read-only draft assistant with citations limited to retrieved precedents.
4. **Thin n8n + air-gap**: workflows only trigger and route on `PolicyDecision.path`; internal compose network, no egress, embedding model baked into the image.
5. **Human review UI**: review panel, SLA tab, approvals as append-only human events.

Step 6 (decisions of 2026-12-07):
6. **Close endpoint**: `POST /yahya/cases/{id}/close` sets `CLS`, appends a stamped `STATUS_CHANGE` event and indexes the case in `closed_cases` at once (an index failure never undoes the close; already closed gives 409).
7. **Correction backfill**: `CorrectionStore.backfill_domain("PAY")`, run by hand, idempotent.
8. **Request correction without a case**: opens a `WAI` case from the intake; `CaseCreateRequest.status` accepts only `NEW`/`WAI`. The old manual "Commit Case" form is hidden while the review panel shows.
9. **Policy 1.1.0**: confidence gate lowered 0.95 -> 0.90 (grounded payroll values score 0.9, so clean sheets can now go green); the OCR-doubt bar stays at 0.95. Pages re-read by the vision model set `review_flag` and always go to `human_review`.
10. **Close-case form in the UI**: hierarchy-search tab, for cases not in `CLS`: reason field + button (`actor="human"`, the backend stamps the current policy version); an empty reason is rejected before any call; the status shows as closed immediately after a rerun. No reopen path.

Step 7 (decisions of 2026-12-07):
11. **Reopen endpoint**: `POST /yahya/cases/{id}/reopen` (`{reason, status ANL|WAI, actor, document_id?}`): only `CLS` (else 409; unknown 404; empty reason 422). Sets the status, clears `close_reason`, appends a stamped `STATUS_CHANGE` (`CLS` -> new status), then calls `sync_closed_cases` so the case leaves `closed_cases` at once; an index failure never undoes the reopening. A reopened case can be closed again.
12. **Reopen button**: hierarchy-search tab, for `CLS` cases: reason field + "إعادة فتح القضية" (resumes as `ANL`). Close and reopen share `_render_status_change`.
13. **Human-review queue**: `GET /yahya/review-queue?limit=` lists documents whose policy path is `human_review` and that have no `CaseEvent` with `actor="human"` and that `document_id` (oldest first; no national ID, no evaluation, no text in the response). No new table. New second tab in the YMG page: count, table, a picker, and the same review panel (`queue-doc-{id}`) fed from the saved intake draft; an approval removes the document from the queue.

---

## 5) Failed Attempts
1. **Sidebar CSS via a normal click in the test browser**: Playwright could not click the collapse button because Streamlit shows it only on hover. Worked around by triggering the click through the page; not a product issue.
2. **Console 404s on `/YMG/_stcore/health` and `/host-config`**: appear only when `/YMG` is the first request; the page then works. Left alone.
3. **Broad cleanup command denied**: one combined command (wildcard `taskkill` + `rm -rf`) was blocked by the permission classifier. Redone narrowly.
4. **Cloud setup**: `git ls-remote` failed ("Repository not found") because the repo was private without a token, fixed by making it public; `StreamlitPageNotFoundError: '1_Document_Details.py'` fixed with root `views/` proxies and dual-path detection in `frontend/app.py`; the backend thread ignored `st.secrets`, fixed by copying secrets to `os.environ`.
5. **Step 6 test expectations**: `test_a_page_re_read_by_the_vision_model_is_not_capped_or_flagged` failed after the VLM rule changed; it encoded the old decision and was rewritten, not worked around.
6. **Commit splitting**: Steps 1-5 were split by file groups, not by hunk, because several files (`documents.py`, `schemas.py`, `config.py`) span steps; intermediate commits may not pass the tests alone, the final one does.

---

## 6) Next Steps
1. **Verify the live deployment**: hard-refresh (Ctrl+F5) and check title, sidebar, `/YMG` page, the close form and the review panel; Reboot the app if stale.
2. **Run the backfill** once on any existing Chroma store (command in section 2).
3. **Local notifier for the review queue** (optional): the queue is now a screen; nothing pushes a message when a document arrives. n8n could poll `GET /yahya/review-queue` and send a summary.
4. **Queue limits**: a document leaves the queue only through a human event that carries its `document_id`; one handled some other way (a case created by hand without the document link) stays listed. Decide whether a "dismiss" action with a reason is needed.
5. **Multi-agent layer**: Executive Orchestrator, Intake Triage, Audit Compliance and Drafting/Reporting agents, with a persisted workflow graph and human approval checkpoints; then an agent-trace UI in Streamlit.
6. **Run the real stack** (Tesseract, local LLM/VLM, Docker, n8n) and fix what only shows up there.
7. **Calibrate with real documents**: the 0.90 gate, OCR thresholds (0.80 vision fallback, 0.95 review), the vision-model review rule, `DRAFT_MAX_DISTANCE=0.75` (a payroll sheet matched a housing-allowance case in the live check), RapidFuzz 82, statutory deadlines.
8. **Field discovery meeting with YMG management** (intake criteria, rejection rules, financial validation, output templates, escalation triggers) and collection of real sample documents.
9. **Institution name**: add it only inside the outgoing files, not in the product.
10. **Optional deeper rename** of `/yahya` routes, files, env names, n8n files and docker network (touches n8n workflows, `api_client.py` and tests).
