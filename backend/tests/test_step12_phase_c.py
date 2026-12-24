"""Step 12 Phase C tests: password-encrypted backup/restore (AES-256-GCM + Scrypt), local PIN/password & idle lock,
local ops endpoints (+ LOCK_ENFORCE_API), and Streamlit Accountant Hub AppTest."""
from __future__ import annotations

import hashlib
import io
import json
import re
import secrets
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from core.config import Settings
from feedback_loop.case_precedents import PrecedentStore
from feedback_loop.chroma_db import CorrectionStore
from feedback_loop.learning_agent import LearningAgent
from main import create_app
from services.backup import (
    HEADER_LEN,
    MAGIC,
    NONCE_LEN,
    SALT_LEN,
    SCRYPT_N,
    SCRYPT_P,
    SCRYPT_R,
    BackupError,
    create_encrypted_backup,
    restore_encrypted_backup,
)
from services.local_lock import LOCK_FILENAME, LocalLockManager, LockError
from tests import samples
from tests.conftest import API_KEY, HEADERS, FakeExtractor, TrigramEmbedding
from tests.test_documents_api import upload

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
HUB_VIEW = FRONTEND / "views" / "4_Accountant_Hub.py"
TEST_KEY = "a" * 64


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ---------------------------------------------------------------------- Encrypted Backup & Restore
def test_encrypted_backup_round_trip_and_key_secret_excluded(tmp_path: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    (storage / "sample.csv").write_text("Name,Net\nAli,5000\n", encoding="utf-8")
    (storage / LOCK_FILENAME).write_text('{"scrypt_hash":"keepme","salt":"00"}', encoding="utf-8")
    chroma = storage / "chroma"
    chroma.mkdir()
    (chroma / "index.bin").write_bytes(b"vec-bytes")

    # Create a real SQLite file
    import sqlite3
    db_path = storage / "app.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
    conn.execute("INSERT INTO notes (body) VALUES ('payroll-ok')")
    conn.commit()
    conn.close()

    archive = create_encrypted_backup(storage, "StrongPass!9", national_id_hash_key=TEST_KEY)
    assert archive.startswith(MAGIC)
    assert TEST_KEY.encode() not in archive
    assert b"payroll-ok" not in archive

    # Wipe data except lock file, then restore
    (storage / "sample.csv").unlink()
    (storage / "chroma" / "index.bin").unlink()
    db_path.unlink()

    summary = restore_encrypted_backup(archive, "StrongPass!9", storage, national_id_hash_key=TEST_KEY)
    assert summary.key_fingerprint_match is True
    assert summary.restored_files == 3
    assert (storage / "sample.csv").read_text(encoding="utf-8").startswith("Name,Net")
    assert (storage / "chroma" / "index.bin").read_bytes() == b"vec-bytes"
    assert "keepme" in (storage / LOCK_FILENAME).read_text(encoding="utf-8")

    conn = sqlite3.connect(str(db_path))
    assert conn.execute("SELECT body FROM notes").fetchone() == ("payroll-ok",)
    conn.close()


def test_encrypted_backup_rejects_wrong_password_tamper_short_pw_and_key_mismatch(tmp_path: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    (storage / "doc.csv").write_text("a,b\n1,2\n", encoding="utf-8")

    with pytest.raises(BackupError):
        create_encrypted_backup(storage, "short")

    archive = create_encrypted_backup(storage, "RightPass!9", national_id_hash_key=TEST_KEY)

    # Wrong password does not destroy existing file
    with pytest.raises(BackupError, match="كلمة المرور"):
        restore_encrypted_backup(archive, "WrongPass!9", storage, national_id_hash_key=TEST_KEY)
    assert (storage / "doc.csv").is_file()

    # Tampered byte fails GCM tag check
    tampered = bytearray(archive)
    tampered[-1] ^= 0xFF
    with pytest.raises(BackupError):
        restore_encrypted_backup(bytes(tampered), "RightPass!9", storage, national_id_hash_key=TEST_KEY)

    # Key mismatch refused
    with pytest.raises(BackupError, match="NATIONAL_ID_HASH_KEY"):
        restore_encrypted_backup(archive, "RightPass!9", storage, national_id_hash_key="b" * 64)


def test_encrypted_backup_rejects_zip_slip(tmp_path: Path):
    storage = tmp_path / "storage"
    storage.mkdir()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.txt", b"pwned")
        zf.writestr("manifest.json", json.dumps({"format_version": 1, "checksums": {}}))

    salt = secrets.token_bytes(SALT_LEN)
    nonce = secrets.token_bytes(NONCE_LEN)
    header = MAGIC + salt + nonce
    key = Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P).derive(b"ValidPass!1")
    archive = header + AESGCM(key).encrypt(nonce, buf.getvalue(), header)

    with pytest.raises(BackupError, match="غير آمن"):
        restore_encrypted_backup(archive, "ValidPass!1", storage)
    assert not (tmp_path / "evil.txt").exists()


# ---------------------------------------------------------------------- Local Lock & Idle Timeout
def test_local_lock_setup_idle_expiry_backoff_and_disable(tmp_path: Path):
    mono = FakeClock(100.0)
    wall = FakeClock(1_700_000_000.0)
    mgr = LocalLockManager(tmp_path, clock=mono, wall_clock=wall)

    assert not mgr.is_configured()
    assert mgr.status().unlocked is True

    token, idle_min = mgr.setup("123456", idle_timeout_minutes=10)
    assert idle_min == 10
    assert "123456" not in (tmp_path / LOCK_FILENAME).read_text(encoding="utf-8")
    assert mgr.status(token).unlocked is True

    # Touch refreshes timeout; advancing past 10 min locks automatically
    mono.advance(500.0)
    assert mgr.validate_and_touch(token) is True
    mono.advance(601.0)
    assert mgr.status(token).unlocked is False
    assert mgr.validate_and_touch(token) is False

    # 5 failed unlock attempts trigger backoff (429)
    for _ in range(5):
        with pytest.raises(LockError) as exc:
            mgr.unlock("000000")
        assert exc.value.status_code == 401
    with pytest.raises(LockError) as exc:
        mgr.unlock("123456")
    assert exc.value.status_code == 429

    wall.advance(31.0)
    new_token, _ = mgr.unlock("123456")
    assert mgr.status(new_token).unlocked is True

    mgr.lock(new_token)
    assert mgr.status(new_token).unlocked is False

    mgr.disable("123456")
    assert not mgr.is_configured()


# ---------------------------------------------------------------------- API Endpoints & LOCK_ENFORCE_API
def test_local_ops_api_lock_backup_and_payroll(tmp_path: Path):
    settings = Settings(
        api_key=API_KEY,
        storage_dir=tmp_path / "storage",
        national_id_hash_key=TEST_KEY,
        lock_enforce_api=True,
    )
    learning = LearningAgent(CorrectionStore(settings.chroma_dir, TrigramEmbedding()), settings)
    precedents = PrecedentStore(settings.precedents_dir, TrigramEmbedding())
    app = create_app(settings, extractor=FakeExtractor(), learning=learning, precedents=precedents)
    with TestClient(app) as client:
        # Requires X-API-Key
        assert client.get("/local/lock/status").status_code == 401
        assert client.get("/health").status_code == 200

        # Upload a document while unlocked (no lock configured yet)
        doc_id = upload(client, "pay.csv", samples.csv_bytes()).json()["document_id"]

        # Configure local lock -> middleware enforces X-Lock-Token on /documents and /local/backup/*
        setup = client.post(
            "/local/lock/setup",
            json={"password": "MyPin!23", "idle_timeout_minutes": 15},
            headers=HEADERS,
        )
        assert setup.status_code == 200
        lock_headers = {**HEADERS, "X-Lock-Token": setup.json()["lock_token"]}

        assert client.get("/documents", headers=HEADERS).status_code == 423
        assert client.post("/local/backup/export", json={"password": "BackupPass!1"}, headers=HEADERS).status_code == 423
        assert client.get("/documents", headers=lock_headers).status_code == 200

        # Backup & restore round-trip through HTTP
        bk = client.post("/local/backup/export", json={"password": "BackupPass!1"}, headers=lock_headers)
        assert bk.status_code == 200 and bk.content.startswith(MAGIC)
        restored = client.post(
            "/local/backup/restore",
            files={"file": ("b.hrabk", bk.content)},
            data={"password": "BackupPass!1"},
            headers=lock_headers,
        )
        assert restored.status_code == 200 and restored.json()["key_fingerprint_match"] is True

        # Payroll team Zero-LLM run + approval-gated export + approval-gated rule save
        run_res = client.post("/local/payroll/run", json={"document_id": doc_id}, headers=lock_headers)
        assert run_res.status_code == 200
        assert run_res.json()["qa_passed"] is True
        assert run_res.json()["audit"]["clean_row_count"] == 2

        assert client.post(
            "/local/payroll/export",
            json={"document_id": doc_id, "part": "bundle_xlsx", "approved": False},
            headers=lock_headers,
        ).status_code == 400
        exp = client.post(
            "/local/payroll/export",
            json={"document_id": doc_id, "part": "issues_csv", "approved": True},
            headers=lock_headers,
        )
        assert exp.status_code == 200 and "text/csv" in exp.headers["content-type"]

        # Rule approval blocks unapproved and PII column names
        assert client.post(
            "/local/payroll/approve-rule",
            json={"document_id": doc_id, "raw_column": "Basic", "field_name": "basic_salary", "approved": False},
            headers=lock_headers,
        ).status_code == 400
        assert client.post(
            "/local/payroll/approve-rule",
            json={"document_id": doc_id, "raw_column": "1098765432", "field_name": "basic_salary", "approved": True},
            headers=lock_headers,
        ).status_code == 400
        ok_rule = client.post(
            "/local/payroll/approve-rule",
            json={"document_id": doc_id, "raw_column": "Basic", "field_name": "basic_salary", "approved": True},
            headers=lock_headers,
        )
        assert ok_rule.status_code == 200 and ok_rule.json()["saved"] is True

        # Deterministic Zero-LLM chat
        chat = client.post(
            "/local/payroll/chat",
            json={"prompt": "نظف الكشف", "document_id": doc_id, "use_llm": False},
            headers=lock_headers,
        )
        assert chat.status_code == 200 and chat.json()["mode"] == "zero_llm"
        assert "بوابة الجودة" in chat.json()["reply_ar"]


# ---------------------------------------------------------------------- Streamlit Accountant Hub UI
def test_accountant_hub_renders_and_runs_zero_llm_payroll(tmp_path: Path, monkeypatch):
    monkeypatch.syspath_prepend(str(FRONTEND))
    from utils.api_client import ApiClient

    settings = Settings(api_key=API_KEY, storage_dir=tmp_path / "storage")
    learning = LearningAgent(CorrectionStore(settings.chroma_dir, TrigramEmbedding()), settings)
    precedents = PrecedentStore(settings.precedents_dir, TrigramEmbedding())
    app = create_app(settings, extractor=FakeExtractor(), learning=learning, precedents=precedents)
    with TestClient(app) as client:
        doc_id = upload(client, "hub.csv", samples.csv_bytes()).json()["document_id"]
        api = ApiClient("http://testserver", API_KEY, client=client)
        monkeypatch.setattr("utils.api_client.shared_client", lambda: api)

        page = AppTest.from_file(str(HUB_VIEW), default_timeout=60).run()
        assert not page.exception, page.exception
        page.button(key="hub_payroll_run").click().run()
        assert not page.exception, page.exception
        assert page.session_state["hub_payroll_report"]["document_id"] == doc_id
        assert page.session_state["hub_payroll_report"]["qa_passed"] is True


def test_api_client_still_has_no_arabic_text():
    source = (FRONTEND / "utils" / "api_client.py").read_text(encoding="utf-8")
    assert re.search(r"[\u0600-\u06FF]", source) is None
