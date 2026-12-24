"""Step 12 Phase C local workstation endpoints: local PIN/idle lock, password-encrypted backup/restore, hardware probe,
and Zero-LLM payroll cleaning/audit/comparison team with explicit human approvals.

All routes require `X-API-Key`. Whenever a local lock is configured, backup/restore routes additionally require a valid
unlocked `X-Lock-Token` (423 Locked otherwise).
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from agent.cleaning import render_clean_and_issues_xlsx, render_clean_csv, render_issues_csv
from agent.config import RemoteModelRefused, build_local_model, local_model_config
from agent.context import AgentContext, ToolInputError
from agent.doc_agent import build_agent
from agent.hardware_probe import resolve_runtime_tier
from agent.memory import save_mapping
from agent.payroll_team import route_intent, run_payroll_pipeline
from agent.qa_gate import verify_memory_entry_safe
from core.security import require_api_key
from database.connection import Database
from document_processing.layout_store import LayoutStore
from services.backup import BackupError, create_encrypted_backup, restore_encrypted_backup
from services.local_lock import LockError, LocalLockManager

router = APIRouter(dependencies=[Depends(require_api_key)])

MAX_BACKUP_UPLOAD_BYTES = 512 * 1024 * 1024
PREVIEW_LIMIT = 50


# ---------------------------------------------------------------------- schemas
class LockSetupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=6, max_length=256)
    idle_timeout_minutes: int = Field(default=15, ge=1, le=120)
    current_password: str | None = Field(default=None, max_length=256)


class LockPasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=256)


class BackupExportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=8, max_length=256)


class PayrollRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: int = Field(ge=1)
    compare_with_document_id: int | None = Field(default=None, ge=1)


class PayrollExportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: int = Field(ge=1)
    part: Literal["bundle_xlsx", "clean_csv", "issues_csv"] = "bundle_xlsx"
    approved: bool = False


class ApproveRuleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: int = Field(ge=1)
    raw_column: str = Field(min_length=1, max_length=200)
    field_name: str = Field(min_length=1, max_length=64)
    approved: bool = False


class PayrollChatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=2000)
    document_id: int | None = Field(default=None, ge=1)
    use_llm: bool = False


# ---------------------------------------------------------------------- helpers
def _lock_mgr(request: Request) -> LocalLockManager:
    mgr = getattr(request.app.state, "local_lock", None)
    if mgr is None:
        mgr = LocalLockManager(request.app.state.settings.storage_dir)
        request.app.state.local_lock = mgr
    return mgr


def _require_unlocked(request: Request, x_lock_token: str | None) -> None:
    if not _lock_mgr(request).validate_and_touch(x_lock_token):
        raise HTTPException(status_code=423, detail="الجلسة مقفلة؛ أدخل رمز القفل للمتابعة.")


def _agent_ctx(request: Request) -> AgentContext:
    state = request.app.state
    return AgentContext(
        settings=state.settings,
        db=state.db,
        learning=state.learning,
        layouts=state.layouts,
        ocr_page=state.ocr_page,
    )


def _download_header(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}


# ---------------------------------------------------------------------- lock endpoints
@router.get("/lock/status")
def lock_status(request: Request, x_lock_token: str | None = Header(default=None)) -> dict:
    return asdict(_lock_mgr(request).status(x_lock_token))


@router.post("/lock/setup")
def lock_setup(body: LockSetupBody, request: Request) -> dict:
    try:
        token, idle_min = _lock_mgr(request).setup(
            body.password,
            idle_timeout_minutes=body.idle_timeout_minutes,
            current_password=body.current_password,
        )
    except LockError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return {"lock_token": token, "idle_timeout_minutes": idle_min, "configured": True, "unlocked": True}


@router.post("/lock/unlock")
def lock_unlock(body: LockPasswordBody, request: Request) -> dict:
    try:
        token, idle_min = _lock_mgr(request).unlock(body.password)
    except LockError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return {"lock_token": token, "idle_timeout_minutes": idle_min, "unlocked": True}


@router.post("/lock/touch")
def lock_touch(request: Request, x_lock_token: str | None = Header(default=None)) -> dict:
    _require_unlocked(request, x_lock_token)
    return asdict(_lock_mgr(request).status(x_lock_token))


@router.post("/lock/lock")
def lock_now(request: Request, x_lock_token: str | None = Header(default=None)) -> dict:
    _lock_mgr(request).lock(x_lock_token)
    return {"locked": True}


@router.post("/lock/disable")
def lock_disable(body: LockPasswordBody, request: Request) -> dict:
    try:
        _lock_mgr(request).disable(body.password)
    except LockError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return {"configured": False, "unlocked": True}


# ---------------------------------------------------------------------- encrypted backup & restore
@router.post("/backup/export")
def backup_export(body: BackupExportBody, request: Request, x_lock_token: str | None = Header(default=None)) -> Response:
    _require_unlocked(request, x_lock_token)
    settings = request.app.state.settings
    try:
        archive = create_encrypted_backup(
            settings.storage_dir,
            body.password,
            db_url=settings.database_url,
            national_id_hash_key=settings.national_id_hash_key,
        )
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return Response(
        content=archive,
        media_type="application/octet-stream",
        headers=_download_header(f"hr-analysis-backup-{stamp}.hrabk"),
    )


@router.post("/backup/restore")
async def backup_restore(
    request: Request,
    file: UploadFile = File(...),
    password: str = Form(...),
    x_lock_token: str | None = Header(default=None),
) -> dict:
    _require_unlocked(request, x_lock_token)
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="ملف النسخة الاحتياطية فارغ.")
    if len(data) > MAX_BACKUP_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="حجم ملف النسخة الاحتياطية يتجاوز الحد المسموح.")

    settings = request.app.state.settings
    old_db = request.app.state.db
    learning = getattr(request.app.state, "learning", None)
    learning_store = getattr(learning, "_store", None) or getattr(learning, "store", None)
    precedents = getattr(request.app.state, "precedents", None)
    try:
        # Release SQLite and ChromaDB handles before replacing files (Windows refuses unlink on open files, and Linux
        # would keep writing to stale unlinked inodes).
        old_db.dispose()
        for store in (learning_store, precedents):
            closer = getattr(store, "close", None)
            if callable(closer):
                closer()
        summary = restore_encrypted_backup(
            data,
            password,
            settings.storage_dir,
            db_url=settings.database_url,
            national_id_hash_key=settings.national_id_hash_key,
        )
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        new_db = Database(settings.db_url, settings.national_id_hash_key)
        new_db.create_tables()
        request.app.state.db = new_db
        request.app.state.layouts = LayoutStore(new_db)
    return asdict(summary)


# ---------------------------------------------------------------------- hardware probe & payroll team
@router.get("/hardware")
def hardware_status(request: Request, x_lock_token: str | None = Header(default=None)) -> dict:
    _require_unlocked(request, x_lock_token)
    settings = request.app.state.settings
    base_url = settings.llm_base_url or "http://localhost:11434/v1"
    try:
        rec = resolve_runtime_tier(
            disk_path=settings.storage_dir,
            llm_base_url=base_url,
            configured_model=settings.llm_model or None,
            check_ollama=True,
        )
    except RemoteModelRefused:
        rec = resolve_runtime_tier(disk_path=settings.storage_dir, check_ollama=False)
        rec_dict = asdict(rec)
        rec_dict["warnings_ar"].append("عنوان LLM_BASE_URL خارج الشبكة المحلية؛ سيعمل النظام بالوضع Zero-LLM فقط.")
        return rec_dict
    return asdict(rec)


@router.post("/payroll/run")
def payroll_run(body: PayrollRunBody, request: Request, x_lock_token: str | None = Header(default=None)) -> dict:
    _require_unlocked(request, x_lock_token)
    ctx = _agent_ctx(request)
    try:
        report = run_payroll_pipeline(
            ctx,
            body.document_id,
            compare_with_document_id=body.compare_with_document_id,
        )
    except ToolInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    clean_preview = [r.record for res in report.cleaning_results for r in res.clean_rows][:PREVIEW_LIMIT]
    issues_preview = [asdict(item) for res in report.cleaning_results for item in res.issues][:PREVIEW_LIMIT]
    qa_checks = [asdict(c) for q in report.qa_results for c in q.checks]
    return {
        "document_id": report.document_id,
        "filename": report.filename,
        "report_ar": report.report_ar,
        "audit": asdict(report.audit),
        "comparison": asdict(report.comparison) if report.comparison else None,
        "qa_passed": report.qa_passed,
        "qa_checks": qa_checks,
        "proposed_rules": [asdict(r) for r in report.proposed_rules if r.suggested_field is not None],
        "clean_preview": clean_preview,
        "issues_preview": issues_preview,
    }


@router.post("/payroll/export")
def payroll_export(body: PayrollExportBody, request: Request, x_lock_token: str | None = Header(default=None)) -> Response:
    _require_unlocked(request, x_lock_token)
    if not body.approved:
        raise HTTPException(status_code=400, detail="يلزم اعتماد المحاسب الصريح قبل تصدير ملفات التنظيف.")
    ctx = _agent_ctx(request)
    try:
        report = run_payroll_pipeline(ctx, body.document_id)
    except ToolInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not report.qa_passed:
        raise HTTPException(status_code=409, detail="تعذر التصدير لأن بوابة الجودة (QA Gate) لم تنجح.")

    primary = report.cleaning_results[0]
    if body.part == "bundle_xlsx":
        data = render_clean_and_issues_xlsx(primary, redact_pii=True)
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=_download_header(f"document-{body.document_id}_cleaned_bundle.xlsx"),
        )
    if body.part == "clean_csv":
        data = render_clean_csv(primary)
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers=_download_header(f"document-{body.document_id}_clean.csv"),
        )
    data = render_issues_csv(primary, redact_pii=True)
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers=_download_header(f"document-{body.document_id}_issues.csv"),
    )


@router.post("/payroll/approve-rule")
def payroll_approve_rule(
    body: ApproveRuleBody,
    request: Request,
    x_lock_token: str | None = Header(default=None),
) -> dict:
    _require_unlocked(request, x_lock_token)
    if not body.approved:
        raise HTTPException(status_code=400, detail="لا تُحفظ أي قاعدة بدون موافقة بشرية صريحة.")
    pii_check = verify_memory_entry_safe(body.raw_column, body.field_name)
    if not pii_check.passed:
        raise HTTPException(status_code=400, detail=pii_check.detail_ar)
    try:
        message = save_mapping(_agent_ctx(request), "column_aliases", body.raw_column, body.field_name, body.document_id)
    except ToolInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"saved": True, "message_ar": message}


@router.post("/payroll/chat")
async def payroll_chat(
    body: PayrollChatBody,
    request: Request,
    x_lock_token: str | None = Header(default=None),
) -> dict:
    """Zero-LLM deterministic routing by default. When `use_llm=True` and a local Ollama endpoint is configured, runs
    a fresh `AsyncOpenAI` client on this FastAPI event loop and returns pending approval items instead of writing."""
    _require_unlocked(request, x_lock_token)
    stages = route_intent(body.prompt)
    ctx = _agent_ctx(request)

    if body.use_llm and request.app.state.settings.llm_configured:
        from agents import Runner

        try:
            cfg = local_model_config(request.app.state.settings)
            model = build_local_model(cfg)
            agent = build_agent(model=model)
            prompt = f"المستند #{body.document_id}: {body.prompt}" if body.document_id else body.prompt
            result = await Runner.run(agent, prompt, context=ctx, max_turns=8)
            pending = [
                {"name": item.name, "arguments": item.arguments or "{}"}
                for item in result.interruptions
            ]
            if pending:
                return {
                    "mode": "local_llm",
                    "stages": stages,
                    "reply_ar": "طلب الوكيل المحلي تنفيذ إجراء حساس ويحتاج موافقتك الصريحة قبل التنفيذ.",
                    "pending_approvals": pending,
                }
            return {
                "mode": "local_llm",
                "stages": stages,
                "reply_ar": str(result.final_output),
                "pending_approvals": [],
            }
        except RemoteModelRefused as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            return {
                "mode": "zero_llm_fallback",
                "stages": stages,
                "reply_ar": f"تعذر تشغيل النموذج المحلي ({type(exc).__name__})؛ تم التحويل التلقائي للوضع الكودي Zero-LLM.",
                "pending_approvals": [],
            }

    if body.document_id is None:
        return {
            "mode": "zero_llm",
            "stages": stages,
            "reply_ar": (
                f"الوضع الكودي (Zero-LLM) جاهز. المسار المحدد لسؤالك: {', '.join(stages)}. "
                "اختر رقم المستند من القائمة لتشغيل التنظيف والتدقيق وبوابة الجودة."
            ),
            "pending_approvals": [],
        }
    try:
        report = run_payroll_pipeline(ctx, body.document_id)
    except ToolInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "mode": "zero_llm",
        "stages": stages,
        "reply_ar": report.report_ar,
        "pending_approvals": [],
    }
