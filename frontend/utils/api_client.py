"""HTTP client for the backend. Every request carries the `X-API-Key` header."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal, NotRequired, TypedDict
from urllib.parse import unquote

import httpx

DEFAULT_API_URL = "http://localhost:8000"
TIMEOUT_SECONDS = 60.0
DRAFT_TIMEOUT_SECONDS = 180.0       # a draft may be written by the local model

ReviewAction = Literal["link_existing", "open_new_case", "request_correction"]
# The event a person's approval leaves on a case; a new case is opened with its ordinary INTAKE event.
REVIEW_EVENT_TYPES = {"link_existing": "REVIEW_LINK", "request_correction": "REVIEW_CORRECTION"}


# A Saudi national ID or iqama (ten digits, the first a 1 or a 2). The same pattern as `backend/services/privacy.py`: the
# frontend image does not hold the backend code, and a test keeps the two in step.
_DIGITS = r"\d" + chr(0x660) + "-" + chr(0x669) + chr(0x6F0) + "-" + chr(0x6F9)      # Latin, Arabic-Indic, Persian
_FIRST_DIGITS = "12" + chr(0x661) + chr(0x662) + chr(0x6F1) + chr(0x6F2)             # a 1 or a 2 in each script
_NATIONAL_ID = re.compile(rf"(?<![{_DIGITS}])[{_FIRST_DIGITS}](?:[\s\-]?[{_DIGITS}]){{9}}(?![{_DIGITS}])")


def looks_like_national_id(text: str) -> bool:
    """True when `text` is, or quotes, a national ID. Such a text is never sent in a GET query: a URL ends up in logs."""
    return _NATIONAL_ID.search(text or "") is not None


class DraftRequest(TypedDict):
    """Exactly one of the two is given: an open case (a P1 alert) or a document with an intake draft (a Yellow Path)."""

    case_id: NotRequired[str]
    document_id: NotRequired[int]


class DraftResponse(TypedDict):
    review_brief_ar: str
    draft_response_ar: str
    recommended_action: ReviewAction
    cited_case_ids: list[str]
    policy_version: str


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class Unreachable(ApiError):
    def __init__(self, url: str):
        super().__init__(0, url)
        self.url = url


class ApiClient:
    def __init__(self, base_url: str, api_key: str, client: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)
        self._headers = {"X-API-Key": api_key}

    @property
    def has_key(self) -> bool:
        return bool(self._headers["X-API-Key"])

    @classmethod
    def from_environment(cls) -> "ApiClient":
        api_url = os.environ.get("API_URL", DEFAULT_API_URL)
        api_key = os.environ.get("API_KEY", "")
        if not api_key:
            try:
                import streamlit as st
                api_key = st.secrets.get("API_KEY", "")
            except Exception:
                pass
        api_key = api_key or "default-cloud-key"
        _ensure_backend_running(api_url, api_key)
        return cls(api_url, api_key)

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        extra_headers = kwargs.pop("headers", None)
        headers = {**self._headers, **(extra_headers or {})}
        try:
            response = self._client.request(method, f"{self.base_url}{path}", headers=headers, **kwargs)
        except httpx.TransportError as exc:
            raise Unreachable(self.base_url) from exc
        if response.is_error:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text
            raise ApiError(response.status_code, detail if isinstance(detail, str) else str(detail))
        return response

    def upload(self, filename: str, data: bytes, auto_intake: bool = True) -> dict:
        """`auto_intake` has the backend evaluate the intake and keep the policy decision; it registers no case."""
        return self._request("POST", "/documents/upload", files={"file": (filename, data)},
                             params={"auto_intake": "true" if auto_intake else "false"}).json()

    def list_documents(self, page: int = 1, page_size: int = 10) -> dict:
        return self._request("GET", "/documents", params={"page": page, "page_size": page_size}).json()

    def get_document(self, document_id: int) -> dict:
        return self._request("GET", f"/documents/{document_id}").json()

    def delete_document(self, document_id: int) -> None:
        self._request("DELETE", f"/documents/{document_id}")

    def get_fields(self, document_id: int) -> list[dict]:
        return self._request("GET", f"/documents/{document_id}/extracted_fields").json()

    def update_field(self, document_id: int, field_id: int, value: str) -> dict:
        return self._request("PUT", f"/documents/{document_id}/fields/{field_id}",
                             json={"corrected_value": value}).json()

    def analytics_summary(self) -> dict:
        return self._request("GET", "/analytics/summary").json()

    def list_corrections(self, page: int = 1, page_size: int = 10) -> dict:
        return self._request("GET", "/feedback/corrections", params={"page": page, "page_size": page_size}).json()

    def export(self, document_id: int) -> "Export":
        response = self._request("GET", f"/documents/{document_id}/export")
        unplaced = response.headers.get("X-Export-Unplaced", "")
        return Export(content=response.content, filename=_download_name(response.headers.get("Content-Disposition", "")),
                      media_type=response.headers.get("Content-Type", "application/octet-stream"),
                      unplaced=[int(item) for item in unplaced.split(",") if item.strip().isdigit()])

    # ------------------------------------------------------------------ YMG System
    def get_intake_draft(self, document_id: int) -> dict | None:
        try:
            return self._request("GET", f"/documents/{document_id}/intake-draft").json()
        except ApiError as err:
            if err.status == 404:
                return None
            raise

    def get_review_queue(self, limit: int = 50) -> list[dict]:
        """Documents the policy gate sent to a person that no person has acted on yet, oldest first."""
        return self._request("GET", "/yahya/review-queue", params={"limit": limit}).json()

    def get_sla_alerts(self, max_days: int = 2) -> list[dict]:
        return self._request("GET", "/yahya/cases/sla-alerts", params={"max_days": max_days}).json()

    def evaluate_intake(self, payload: dict) -> dict:
        return self._request("POST", "/yahya/intake/evaluate", json=payload).json()

    def create_case(self, payload: dict) -> dict:
        return self._request("POST", "/yahya/cases", json=payload).json()

    def get_case(self, case_id: str) -> dict:
        return self._request("GET", f"/yahya/cases/{case_id}").json()

    def add_case_event(self, case_id: str, payload: dict) -> dict:
        return self._request("POST", f"/yahya/cases/{case_id}/events", json=payload).json()

    def close_case(self, case_id: str, reason: str) -> dict:
        """A person closes a case: the backend sets CLS, appends the STATUS_CHANGE event stamped with the policy version in
        force, and indexes the case as a precedent. Returns the closed case."""
        return self._request("POST", f"/yahya/cases/{case_id}/close", json={"reason": reason, "actor": "human"}).json()

    def reopen_case(self, case_id: str, reason: str) -> dict:
        """A person reopens a closed case: the backend sets ANL, appends the stamped STATUS_CHANGE event and takes the case
        out of the precedent index. Returns the reopened case."""
        return self._request("POST", f"/yahya/cases/{case_id}/reopen", json={"reason": reason, "actor": "human"}).json()

    def generate_draft(self, payload: DraftRequest) -> DraftResponse:
        """A review brief and a draft reply for a person to read. Nothing is written to the registry."""
        return self._request("POST", "/api/v1/drafts/generate", json=payload, timeout=DRAFT_TIMEOUT_SECONDS).json()

    def approve_draft(self, action: ReviewAction, *, policy_version: str, description: str, reason: str | None = None,
                      case_id: str | None = None, intake: dict | None = None, document_id: int | None = None) -> dict:
        """A person's approval, written to the registry as a human act stamped with the policy version.

        `open_new_case` registers `intake` as a new case (its EV-001 is the record). A correction request with no `case_id`
        does the same, but the case is opened in WAI (waiting for the correction). Anything else appends one event to
        `case_id`. Returns the new case or the new event."""
        stamp = {"actor": "human", "policy_version": policy_version}
        opens_case = action == "open_new_case" or (action == "request_correction" and not case_id)
        if opens_case:
            if not intake:
                raise ValueError(f"{action} needs the intake to register")
            status = "WAI" if action == "request_correction" else "NEW"
            return self.create_case({**intake, **stamp, "document_id": document_id, "status": status,
                                     "initial_event_description": description})
        if action not in REVIEW_EVENT_TYPES:
            raise ValueError(f"unknown action: {action}")
        if not case_id:
            raise ValueError(f"{action} needs the case to record it on")
        return self.add_case_event(case_id, {**stamp, "event_type": REVIEW_EVENT_TYPES[action], "description": description,
                                             "new_value": action, "reason": reason, "document_id": document_id})

    def search_yahya(self, query: str) -> list[dict]:
        return self._request("GET", "/yahya/search", params={"q": query}).json()

    def export_yahya_sync(self, format: str = "json") -> httpx.Response:
        return self._request("GET", "/yahya/sync-export", params={"format": format})

    # ------------------------------------------------------------------ Step 12 Phase C: local lock, backup & payroll
    @staticmethod
    def _lock_headers(lock_token: str | None) -> dict[str, str]:
        return {"X-Lock-Token": lock_token} if lock_token else {}

    def get_lock_status(self, lock_token: str | None = None) -> dict:
        return self._request("GET", "/local/lock/status", headers=self._lock_headers(lock_token)).json()

    def setup_lock(self, password: str, idle_timeout_minutes: int = 15, current_password: str | None = None) -> dict:
        payload: dict = {"password": password, "idle_timeout_minutes": idle_timeout_minutes}
        if current_password:
            payload["current_password"] = current_password
        return self._request("POST", "/local/lock/setup", json=payload).json()

    def unlock_session(self, password: str) -> dict:
        return self._request("POST", "/local/lock/unlock", json={"password": password}).json()

    def touch_lock(self, lock_token: str) -> dict:
        return self._request("POST", "/local/lock/touch", headers=self._lock_headers(lock_token)).json()

    def lock_session(self, lock_token: str | None = None) -> dict:
        return self._request("POST", "/local/lock/lock", headers=self._lock_headers(lock_token)).json()

    def disable_lock(self, current_password: str) -> dict:
        return self._request("POST", "/local/lock/disable", json={"password": current_password}).json()

    def export_backup(self, password: str, lock_token: str | None = None) -> "Export":
        response = self._request(
            "POST", "/local/backup/export",
            json={"password": password},
            headers=self._lock_headers(lock_token),
            timeout=DRAFT_TIMEOUT_SECONDS,
        )
        return Export(
            content=response.content,
            filename=_download_name(response.headers.get("Content-Disposition", "")) or "hr-analysis-backup.hrabk",
            media_type=response.headers.get("Content-Type", "application/octet-stream"),
            unplaced=[],
        )

    def restore_backup(self, filename: str, data: bytes, password: str, lock_token: str | None = None) -> dict:
        return self._request(
            "POST", "/local/backup/restore",
            files={"file": (filename, data)},
            data={"password": password},
            headers=self._lock_headers(lock_token),
            timeout=DRAFT_TIMEOUT_SECONDS,
        ).json()

    def get_hardware_status(self, lock_token: str | None = None) -> dict:
        return self._request("GET", "/local/hardware", headers=self._lock_headers(lock_token)).json()

    def run_payroll_team(self, document_id: int, compare_with_document_id: int | None = None,
                         lock_token: str | None = None) -> dict:
        payload: dict = {"document_id": document_id}
        if compare_with_document_id is not None:
            payload["compare_with_document_id"] = compare_with_document_id
        return self._request("POST", "/local/payroll/run", json=payload,
                             headers=self._lock_headers(lock_token)).json()

    def export_payroll_part(self, document_id: int, part: Literal["bundle_xlsx", "clean_csv", "issues_csv"],
                            lock_token: str | None = None) -> "Export":
        response = self._request(
            "POST", "/local/payroll/export",
            json={"document_id": document_id, "part": part, "approved": True},
            headers=self._lock_headers(lock_token),
        )
        return Export(
            content=response.content,
            filename=_download_name(response.headers.get("Content-Disposition", "")) or part,
            media_type=response.headers.get("Content-Type", "application/octet-stream"),
            unplaced=[],
        )

    def approve_payroll_rule(self, document_id: int, raw_column: str, field_name: str,
                             lock_token: str | None = None) -> dict:
        return self._request(
            "POST", "/local/payroll/approve-rule",
            json={"document_id": document_id, "raw_column": raw_column, "field_name": field_name, "approved": True},
            headers=self._lock_headers(lock_token),
        ).json()

    def payroll_chat(self, prompt: str, document_id: int | None = None, use_llm: bool = False,
                     lock_token: str | None = None) -> dict:
        payload: dict = {"prompt": prompt, "use_llm": use_llm}
        if document_id is not None:
            payload["document_id"] = document_id
        return self._request(
            "POST", "/local/payroll/chat",
            json=payload,
            headers=self._lock_headers(lock_token),
            timeout=DRAFT_TIMEOUT_SECONDS,
        ).json()



@dataclass
class Export:
    content: bytes
    filename: str
    media_type: str
    unplaced: list[int]     # ids of corrected fields the backend could not find in the file


def _download_name(disposition: str) -> str:
    """The UTF-8 file name of a Content-Disposition header, which carries Arabic names."""
    for part in disposition.split(";"):
        part = part.strip()
        if part.startswith("filename*=UTF-8''"):
            return unquote(part[len("filename*=UTF-8''"):])
    return "export"


def _ensure_backend_running(api_url: str, api_key: str) -> None:
    """If deployed on Streamlit Cloud or standalone container where backend is local and not yet started,
    spin up the FastAPI app in a background daemon thread."""
    if "localhost" not in api_url and "127.0.0.1" not in api_url:
        return
    import threading, time, sys
    from pathlib import Path
    try:
        with httpx.Client(timeout=1.0) as check_client:
            res = check_client.get(f"{api_url.rstrip('/')}/health")
            if res.status_code == 200:
                return
    except Exception:
        pass

    project_root = Path(__file__).resolve().parent.parent.parent
    backend_dir = project_root / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    try:
        import uvicorn
        from main import create_app
        from core.config import load_settings
        
        try:
            import streamlit as st
            for k, v in st.secrets.items():
                if isinstance(v, str) and k not in os.environ:
                    os.environ[k] = v
        except Exception:
            pass

        storage_dir = project_root / "storage"
        storage_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        if api_key and not env.get("API_KEY"):
            env["API_KEY"] = api_key
        env["STORAGE_DIR"] = str(storage_dir)
        settings = load_settings(env)
        app = create_app(settings)
        port = int(api_url.split(":")[-1].split("/")[0]) if ":" in api_url else 8000
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        t = threading.Thread(target=server.run, daemon=True)
        t.start()
        time.sleep(2.0)
    except Exception:
        pass


@lru_cache(maxsize=1)
def shared_client() -> ApiClient:
    """One client for every page of the running app."""
    return ApiClient.from_environment()
