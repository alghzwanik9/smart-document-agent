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
- **Workspace**: `D:\DEV\ACTIVE\smart-document-agent` on `main` (`dev` and `origin/dev` synced with `main` / `origin/main`). Step 9 fixes and the trimmed `AGENTS.md` are committed and pushed (2026-12-22, `0c03e1b`). Step 10 (keyed national-ID hash) is committed and pushed on `main` and `dev` (2026-12-22, `b3b5b18`). Pushes use the `alghzwanik9` account (set in the `origin` URL); the stored default GitHub login on this machine is another account without write access. `samples/` (including `samples/gdrive_stress/` with six heavy stress-test files `06`–`11` pulled from Google Drive `مشروع ادارة HR`) is git-ignored.
- **Tests**: `cd backend && ..\.venv\Scripts\python -m pytest` gives **592 passed** (baseline 276; Step 8 had 578; Step 9 had 580; Step 10 adds 12 in `test_national_id_key.py`).
- **Local Docker stack (live-verified 2026-12-17)**: all four containers (`ollama`, `backend`, `frontend` on `http://localhost:8501`, `n8n` on `http://127.0.0.1:5678`) build and run on the air-gapped `docker-compose.yml` network (`yahya_internal`). `ollama` runs `qwen2.5:7b` (`4.7 GB`) on **100% NVIDIA GPU** (`RTX 2060 SUPER`, `8 GB VRAM`). `.env` has `LLM_BASE_URL=http://ollama:11434/v1`, `LLM_MODEL=qwen2.5:7b`, `LLM_CHUNK_CHARS=4000`, `VLM_MODEL=` (empty). All six heavy stress-test files (`06`–`11`) pass end-to-end against the live Docker stack and remain loaded in the Docker `storage` volume for inspection.
- **Policy gate**: `POLICY_VERSION = "1.1.0"`. Green path only if `NO_MATCH`, extraction confidence >= **0.90**, no payroll warnings, domain PAY/COR, amount <= 50000, no P1, no OCR doubt (OCR confidence >= 0.95), no page re-read by the vision model. Everything else is `human_review`.
- **Live site**: `https://smart-document-agent-k9.streamlit.app` (auto-redeploys on push). **Fixed by a Reboot (2026-12-07, reported by the user; not re-checked by Claude):** after the Step 7 push the `/YMG` page showed `ImportError: cannot import name 'DraftRequest' from 'utils.api_client'`, caused by a stale module in the running process. After Manage app -> Reboot app it works. After any push that adds names to a frontend module, expect to need a Reboot; if the old name or old pages persist after ~10 minutes, Reboot too. The cloud app cannot reach the air-gapped stack anyway.
- **Secrets**: Streamlit Cloud has `API_KEY` and `TABLE_EXTRACTION = "1"`. The key value is not recorded here. For local runs set `API_KEY` (see `.env.example`).
- **Intentionally unchanged internal identifiers** (user confirmed): API routes `/yahya` and `/api/v1/yahya`, `backend/api/v1/yahya_system.py`, `YahyaHierarchyOut`, `frontend/views/3_Yahya_Intake.py`, `YAHYA_TITLE` / `YAHYA_CAPTION`, `YAHYA_BACKEND_URL`, docker network `yahya_internal`, n8n file names and tags. The fixture person "د. يحيى بن محمد الغامدي" is fictitious.
- **National-ID hash key**: `NATIONAL_ID_HASH_KEY` is **not set** yet in the local `.env` or in Streamlit Cloud secrets, so both still store a plain sha256 (the backend logs a warning at startup). Setting it moves every stored hash once at the next start; from then on that database refuses to start without the same key.
- **Pending one-off action**: run the correction backfill on any existing Chroma store: `cd backend && python -m feedback_loop.backfill_domain` (default domain PAY).

---

## 3) Active Files
- `backend/services/privacy.py` (`hash_national_id(value, key)`, `hash_national_id_for(session, value)`, `wrap_national_id_hash`, `national_id_key_fingerprint`) and `backend/database/connection.py` (`Database(url, national_id_key)`, scheme check, `NationalIdKeyMismatch`, one-time migration + VACUUM); `app_meta` table in `database/models.py`.
- `backend/services/policy_gate.py`: pure gate (`CONFIDENCE_MIN = 0.90`, `OCR_CONFIDENCE_MIN = 0.95`, reasons `ocr:below_threshold`, `ocr:vlm_reread`).
- `backend/api/v1/yahya_system.py`: governance API incl. `POST /yahya/cases/{id}/close`, `POST /yahya/cases/{id}/reopen` and `GET /yahya/review-queue`; `backend/services/intake_matcher.py`: matching, business days, `new_case_event`.
- `backend/api/v1/documents.py`, `backend/document_processing/*`: ingestion, SHA-256 dedup, OCR preprocessing (`ocr.py` incl. ruled-table grid stripping/reconstruction and bidi-mark cleanup; `pdf_parser.py` at `250 DPI`) and vision-model fallback, LLM extraction (`llm_extractor.py` incl. `INTAKE_DRAFT_MAX_CHARS = 4000` head+tail excerpting and non-payroll dossier routing).
- `backend/api/v1/drafts.py`, `backend/agents/draft_assistant.py`: read-only draft assistant (`POST /drafts/generate`).
- `backend/feedback_loop/chroma_db.py` (verified, domain-scoped corrections, `backfill_domain`), `backfill_domain.py`, `case_precedents.py` and `backend/services/precedents.py` (closed-case RAG), `backend/services/privacy.py`.
- `backend/core/schemas.py`, `config.py`, `database/models.py`: schemas (`CaseCloseRequest`, `CaseReopenRequest`, `ReviewQueueItemOut`, `CaseCreateRequest.status`), settings, SQLAlchemy models.
- `frontend/views/3_Yahya_Intake.py`: governance UI (intake, review queue, SLA, hierarchy search with the close/reopen form, export); `frontend/components/review_panel.py`: human-review panel.
- `frontend/utils/api_client.py` (`generate_draft`, `approve_draft`, `close_case`, `reopen_case`, `get_review_queue`), `strings.py` (all Arabic text), `rtl.py`, `frontend/app.py`.
- `streamlit_app.py`, `packages.txt`, root `views/`: Streamlit Cloud entrypoint and proxies.
- `docker-compose.yml` (now with NVIDIA GPU reservation for `ollama`), `docker-compose.setup.yml`, `Dockerfile.backend`, `backend/requirements.txt` (`tokenizers<1.0.0`), `.env.example` (`LLM_CHUNK_CHARS=4000`), `n8n/workflows/yahya-auto-intake.json`, `yahya-sla-cron.json`: air-gapped stack and thin automations.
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

Step 8 (decisions of 2026-12-08, after a live end-to-end test with `samples/`):
14. **Close needs a real reason**: `POST /yahya/cases/{id}/close` strips `reason` and answers 422 when it is blank (as `reopen` does); the stored reason is the stripped one. Regression tests in `test_case_lifecycle.py`.
15. **National IDs in the access log**: `GET /yahya/search` keeps its contract. `services.privacy.RedactAccessLog` (installed once by `protect_access_log()` from `create_app`) rewrites the request line of `uvicorn.access` (decoded first, so Arabic digits, `+` and `%20` are caught) to `[redacted-id]`, ASCII on purpose (a cp1252 console drops Arabic log lines). The search box does not send a text that looks like an ID and shows `SEARCH_NATIONAL_ID_WARNING`; the regex is duplicated in `frontend/utils/api_client.py` (the frontend image has no backend code) and a test keeps the two equal.
16. **Uploads ask for `auto_intake` and a duplicate completes the decision**: `ApiClient.upload(..., auto_intake=True)`. A duplicate upload with `auto_intake=true` of a `completed` document without a policy decision runs `ensure_intake_decision` in the background: payroll drafts are rebuilt from `extracted_fields` (corrections win), other documents are only evaluated from the stored draft; no file re-read, no model call, nothing registered; a document that already has a decision is untouched; a `pending`/`processing` one is skipped. The response stays 200 `duplicate: true`; the upload box says "already uploaded as document #N" (`UPLOAD_DUPLICATE`).
17. **No plain national ID in intake drafts**: `document_intake_drafts.national_id_hash` (sha256) replaces `national_id`; `GET /documents/{id}/intake-draft` returns `national_id_hash` only. `IntakeEvaluationRequest` and `CaseCreateRequest` accept `national_id_hash` (64 hex; `national_id` wins when both are sent). Startup moves any old plain value into the hash column, blanks it and vacuums. The form no longer prefills the ID (it shows a note) and sends the hash unless the user types an ID; the n8n case body forwards `national_id_hash`. A hash of 10 digits can be brute-forced: a salted/HMAC hash would need every stored hash migrated (decision left open, Next Steps).

Step 9 (2026-12-17 — live Docker + GPU bring-up and heavy stress-test fixes):
18. **ChromaDB / `tokenizers` build fix**: `tokenizers 1.0.0` dropped `Tokenizer.enable_truncation`, breaking `DefaultEmbeddingFunction` warm-up in `Dockerfile.backend`. Pinned `tokenizers<1.0.0` in `backend/requirements.txt`.
19. **NVIDIA GPU passthrough for Ollama**: added `deploy.resources.reservations.devices` (`driver: nvidia, count: 1, capabilities: [gpu]`) to `ollama` in `docker-compose.yml`. `ollama ps` moved from `100% CPU` to `100% GPU` (`4.8 GB` on RTX 2060 SUPER); a 5-page / 15-employee narrative PDF went from `120.3s ReadTimeout` on CPU to `22.6s completed` (15/15 records) on GPU.
20. **Ruled-table OCR reconstruction**: solid black grid lines + `MedianFilter(3)` at `200 DPI` caused Tesseract's layout segmenter (`--psm 3`) to skip ~90% of table cells on `10_stress_heavy_scanned_15pages.pdf` (`ocr_confidence = 0.6424`, `0` rows in `186.3s`). Raised `OCR_DPI` to `250` in `pdf_parser.py`, stripped invisible Unicode bidi marks (`_BIDI_MARKS`), and added `_read_ruled_table` in `ocr.py` (activates only when `>= 3` continuous horizontal and vertical grid borders exist; erases ruling lines, runs `--psm 6` full-page + narrow column strips for IDs/numbers, and emits ` | `-delimited rows). Result on `10_stress_heavy_scanned_15pages.pdf`: **`270/270` rows (`1,602` fields) in `36.14s` at `ocr_confidence = 0.9087`**.
21. **Ollama context-window safety & non-payroll dossier routing**: `12,000` Arabic characters (~7,500 tokens) overflowed Ollama's default `4096`-token context window, truncating the `system` prompt and opening header on `11_stress_ymg_mega_case_dossier.docx` (`failed` after `200.3s`). Set `LLM_CHUNK_CHARS=4000` in `.env`/`.env.example`, capped `extract_intake_draft` via `_intake_excerpt` (`INTAKE_DRAFT_MAX_CHARS = 4000`, keeping head + 700-char tail), rejected non-empty dicts with no `IntakeDraftExtraction` keys in `_parse_intake_draft` (so `extra="ignore"` cannot silently pass unrelated JSON), and made free-text `LLMExtractor.extract` return `[]` when no record carries any salary amount (`AMOUNT_FIELDS`). Result on `11_stress_ymg_mega_case_dossier.docx`: **`completed` in `10.54s`** with full intake draft (`domain=PAY`, `FIN-2026-99412`, `طارق بن سعد القحطاني`, `EMP-99001`, `185,450 SAR`, `2026-12-10`, `priority=P1`, `policy=human_review` `["priority:P1", "amount:over_limit"]`). All six stress files (`06` 5,000-row XLSX `8.2s`, `07` 3,000-row CSV w/ 55 anomalies `4.1s`, `08` 1,200-row multi-table DOCX `2.0s`, `09` 60-page ruled PDF `12.3s`, `10` 15-page scanned PDF `36.1s`, `11` mega dossier DOCX `10.5s`) now complete cleanly.

Step 10 (2026-12-22, user chose this next step):
24. **Keyed national-ID hash**: `national_id_hash = HMAC-SHA256(NATIONAL_ID_HASH_KEY, sha256(id))`; without the key it stays the bare sha256 (old behaviour + startup warning). Wrapping the sha256 lets an existing database move to the key without knowing any ID. Key: env var, >= 32 chars (else startup error), hidden from the settings repr; in compose only `backend` gets it (`frontend`/`n8n` blank it, since `env_file` passes all of `.env`).
25. **Migration and guard**: new table `app_meta` holds `national_id_hash_scheme = hmac-sha256:<16-hex key fingerprint>`. First start with a key wraps every `person_records` and `document_intake_drafts` hash and writes the mark in one transaction, then VACUUM; restarts do nothing. A keyed database refuses to start without its key or with another (`NationalIdKeyMismatch`). No key rotation yet (open question in blueprint section 16).
26. **Key path**: each `Database` session carries the key in `session.info`; intake (`documents.py`), matching (`intake_matcher.py`) and case creation (`yahya_system.py`) hash through `hash_national_id_for(session, ...)`. API contract unchanged (64 hex); the hash an intake draft returns is the keyed one and is accepted back as is; a sha256 computed by an outside client no longer matches.
27. **Docs**: Step 9 and Step 10 added to blueprint section 17; `.env.example`, README and `SECURITY_AND_DATA_PRIVACY_AR.md` mention the key.

Claude Code setup (2026-12-20/22, `/doctor`):
22. **`AGENTS.md` cut to two lines** (summary + `blueprint.md` pointer, Arabic/RTL rule). The user wants it kept minimal: stack, MVP, design and the skills table live in `blueprint.md`, the requirements files and `skills.manifest.json`; do not copy them back. A tool named planning-studio may regenerate a skills section there.
23. **Auto mode is the default permission mode** (`~/.claude/settings.json`, user scope, all projects).

---

## 5) Failed Attempts
1. **Sidebar CSS via a normal click in the test browser**: Playwright could not click the collapse button because Streamlit shows it only on hover. Worked around by triggering the click through the page; not a product issue.
2. **Console 404s on `/YMG/_stcore/health` and `/host-config`**: appear only when `/YMG` is the first request; the page then works. Left alone.
3. **Broad cleanup command denied**: one combined command (wildcard `taskkill` + `rm -rf`) was blocked by the permission classifier. Redone narrowly.
4. **Cloud setup**: `git ls-remote` failed ("Repository not found") because the repo was private without a token, fixed by making it public; `StreamlitPageNotFoundError: '1_Document_Details.py'` fixed with root `views/` proxies and dual-path detection in `frontend/app.py`; the backend thread ignored `st.secrets`, fixed by copying secrets to `os.environ`.
5. **Step 6 test expectations**: `test_a_page_re_read_by_the_vision_model_is_not_capped_or_flagged` failed after the VLM rule changed; it encoded the old decision and was rewritten, not worked around.
6. **Commit splitting**: Steps 1-5 were split by file groups, not by hunk, because several files (`documents.py`, `schemas.py`, `config.py`) span steps; intermediate commits may not pass the tests alone, the final one does.
7. **Live `ImportError` after Step 7 push**: Streamlit Cloud logs (Python 3.14) show `cannot import name 'DraftRequest' from 'utils.api_client' (/mount/src/smart-document-agent/frontend/uti...)`. The path is the right file, so the running process held an old module; the Reboot fixed it (user report), which supports that cause. `frontend/app.py` already works around the same problem for `strings` with `importlib.reload(strings)`. No code was changed for it.

---

## 6) Next Steps
1. **Verify the live deployment after the Reboot**: Ctrl+F5 on `/YMG`; check the new review-queue tab, the close/reopen form and the review panel. If the `ImportError` returns after later pushes, harden `frontend/app.py` by reloading `utils.api_client` next to `strings` (small change, needs a check that `shared_client` caching is not reset).
1b. **Live test with fictitious data (awaiting the user's approval)**: on 2026-12-07 Claude checked the live `/YMG` page in a browser after the Reboot (no `ImportError`, five tabs, the review-queue tab shows its empty state). Not tested live: the close/reopen form and the review panel with a real document, because that writes to the live database. Proposed: use `samples/` and made-up names only; never upload real employee data to the cloud app (PDPL, data sovereignty); real documents are for the local stack.
2. **Run the backfill** once on any existing Chroma store (command in section 2).
3. **Local notifier for the review queue** (optional): the queue is now a screen; nothing pushes a message when a document arrives. n8n could poll `GET /yahya/review-queue` and send a summary.
4. **Queue limits**: a document leaves the queue only through a human event that carries its `document_id`; one handled some other way (a case created by hand without the document link) stays listed. Decide whether a "dismiss" action with a reason is needed.
5. **Multi-agent layer**: Executive Orchestrator, Intake Triage, Audit Compliance and Drafting/Reporting agents, with a persisted workflow graph and human approval checkpoints; then an agent-trace UI in Streamlit.
0. **Set the national-ID hash key**: Step 10 is committed and pushed on `main` and `dev` (`b3b5b18`). Generate `python -c "import secrets; print(secrets.token_hex(32))"`, put it in the local `.env` as `NATIONAL_ID_HASH_KEY`, keep a copy outside the server, rebuild `backend`, and check its log for "National-ID hashes moved to the keyed scheme". Decide whether the Streamlit Cloud demo gets a key too (it holds only fictitious data).
6. **Finish the n8n import**: Step 9 is pushed and now logged in `blueprint.md` section 17; check the live site and Reboot it if it shows an ImportError. The real Docker + GPU Ollama + Tesseract stack is verified against all six heavy stress files (`06`–`11`). Then import/activate `n8n/workflows/yahya-auto-intake.json` and `yahya-sla-cron.json` in `http://127.0.0.1:5678`, and optionally pull a small vision model (`VLM_MODEL`, e.g. `qwen2.5vl:3b` or `qwen2.5vl:7b`) for degraded unruled/handwritten scans below `0.80` OCR confidence.
7. **Calibrate with real documents**: the 0.90 gate, OCR thresholds (0.80 vision fallback, 0.95 review), the vision-model review rule, `DRAFT_MAX_DISTANCE=0.75` (a payroll sheet matched a housing-allowance case in the live check), RapidFuzz 82, statutory deadlines.
8. **Field discovery meeting with YMG management** (intake criteria, rejection rules, financial validation, output templates, escalation triggers) and collection of real sample documents.
9. **Institution name**: add it only inside the outgoing files, not in the product.
10. **Optional deeper rename** of `/yahya` routes, files, env names, n8n files and docker network (touches n8n workflows, `api_client.py` and tests).
11. **National-ID key rotation and backup** (Step 10 left it open): where the institution keeps the key copy, and whether rotation is needed (it would re-wrap the current keyed hash, since the bare sha256 is not kept).
