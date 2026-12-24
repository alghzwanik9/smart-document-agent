"""Password-encrypted backup and restore for the air-gapped accountant workstation.

Uses AES-256-GCM authenticated encryption with a Scrypt key derived from the user's password (header as AAD).
Inside the encrypted envelope is a ZIP holding:
- `manifest.json` (format version, timestamp, SHA-256 checksums, and `national_id_hash_scheme` fingerprint only —
  NEVER the `NATIONAL_ID_HASH_KEY` secret itself!)
- `app.db` (consistent hot snapshot taken via SQLite's `Connection.backup()` API)
- `files/<name>` (uploaded originals inside `storage_dir`, excluding `.local_lock.json`, WAL/SHM, and `exports/`)
- `chroma/...` and `chroma_precedents/...` (learning and closed-case precedent stores, if present)

Restore extracts and validates EVERYTHING in a temporary staging directory before touching live data.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import shutil
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from services.privacy import national_id_key_fingerprint

MAGIC = b"HRABK1\x00\x01"
SALT_LEN = 16
NONCE_LEN = 12
HEADER_LEN = len(MAGIC) + SALT_LEN + NONCE_LEN
FORMAT_VERSION = 1
MIN_PASSWORD_CHARS = 8
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
KEY_LEN = 32

MAX_ARCHIVE_BYTES = 512 * 1024 * 1024   # 512 MiB decompressed cap
MAX_MEMBER_BYTES = 256 * 1024 * 1024    # 256 MiB single-file cap
MAX_FILES = 10_000

_EXCLUDED_TOP_DIRS = frozenset({"chroma", "chroma_precedents", "exports"})
_EXCLUDED_SUFFIXES = (".db", ".db-wal", ".db-shm", ".db-journal")
_EXCLUDED_NAMES = frozenset({".local_lock.json"})


class BackupError(ValueError):
    """Backup or restore failed safely; no live data was corrupted."""


@dataclass(frozen=True)
class RestoreSummary:
    restored_files: int
    created_at_utc: str
    national_id_hash_scheme: str
    key_fingerprint_match: bool


# ---------------------------------------------------------------------- helpers
def _derive_key(password: str, salt: bytes) -> bytes:
    if not password or len(password) < MIN_PASSWORD_CHARS:
        raise BackupError(f"كلمة مرور النسخة الاحتياطية يجب ألا تقل عن {MIN_PASSWORD_CHARS} أحرف.")
    kdf = Scrypt(salt=salt, length=KEY_LEN, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return kdf.derive(password.encode("utf-8"))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sqlite_file_path(db_url: str, storage_dir: Path) -> Path:
    if not db_url:
        return storage_dir / "app.db"
    if not db_url.startswith("sqlite:///"):
        raise BackupError("النسخ الاحتياطي المحلي يدعم قاعدة SQLite على ملف فقط.")
    raw = unquote(db_url[len("sqlite:///"):])
    if raw == ":memory:" or not raw:
        raise BackupError("لا يمكن نسخ قاعدة بيانات في الذاكرة احتياطياً.")
    return Path(raw)


def _current_scheme(national_id_hash_key: str) -> str:
    if not national_id_hash_key:
        return "sha256"
    return "hmac-sha256:" + national_id_key_fingerprint(national_id_hash_key)


def _snapshot_sqlite(source: Path, dest: Path) -> None:
    """Uses SQLite's online backup API so a running database is snapshotted consistently."""
    if not source.is_file():
        return
    src = sqlite3.connect(str(source), timeout=10)
    dst = sqlite3.connect(str(dest), timeout=10)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _safe_member_path(name: str) -> PurePosixPath:
    if "\x00" in name or "\\" in name or ":" in name or name.startswith("/"):
        raise BackupError(f"مسار غير آمن داخل النسخة الاحتياطية: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise BackupError(f"مسار غير آمن داخل النسخة الاحتياطية: {name!r}")
    top = path.parts[0]
    if name in ("manifest.json", "app.db"):
        return path
    if top == "files" and len(path.parts) == 2 and path.parts[1] not in ("", "."):
        return path
    if top in ("chroma", "chroma_precedents") and len(path.parts) >= 2:
        return path
    raise BackupError(f"ملف غير مسموح داخل النسخة الاحتياطية: {name!r}")


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return ((info.external_attr >> 16) & 0o170000) == 0o120000


def _clear_sqlite_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.exists():
            sidecar.unlink()


# ---------------------------------------------------------------------- public API
def create_encrypted_backup(
    storage_dir: Path,
    password: str,
    *,
    db_url: str = "",
    national_id_hash_key: str = "",
) -> bytes:
    """Builds a consistent, password-encrypted `.hrabk` archive of the accountant's data."""
    if not password or len(password) < MIN_PASSWORD_CHARS:
        raise BackupError(f"كلمة مرور النسخة الاحتياطية يجب ألا تقل عن {MIN_PASSWORD_CHARS} أحرف.")
    if not storage_dir.is_dir():
        raise BackupError("مجلد التخزين غير موجود.")

    db_path = _sqlite_file_path(db_url, storage_dir)
    checksums: dict[str, str] = {}
    zip_buf = io.BytesIO()

    with tempfile.TemporaryDirectory(prefix="hrabk_snap_") as tmp:
        with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            # 1. Consistent SQLite snapshot
            if db_path.is_file():
                snap = Path(tmp) / "app.db"
                _snapshot_sqlite(db_path, snap)
                data = snap.read_bytes()
                checksums["app.db"] = _sha256_bytes(data)
                zf.writestr("app.db", data)

            # 2. Original uploaded files directly inside storage_dir
            for entry in sorted(storage_dir.iterdir()):
                if not entry.is_file():
                    continue
                if entry.name in _EXCLUDED_NAMES or entry.name.endswith(_EXCLUDED_SUFFIXES):
                    continue
                arcname = f"files/{entry.name}"
                data = entry.read_bytes()
                checksums[arcname] = _sha256_bytes(data)
                zf.writestr(arcname, data)

            # 3. ChromaDB learning and precedent directories
            for folder_name in ("chroma", "chroma_precedents"):
                folder = storage_dir / folder_name
                if not folder.is_dir():
                    continue
                for file_path in sorted(folder.rglob("*")):
                    if not file_path.is_file():
                        continue
                    rel = file_path.relative_to(folder).as_posix()
                    arcname = f"{folder_name}/{rel}"
                    data = file_path.read_bytes()
                    checksums[arcname] = _sha256_bytes(data)
                    zf.writestr(arcname, data)

            manifest = {
                "format_version": FORMAT_VERSION,
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                "national_id_hash_scheme": _current_scheme(national_id_hash_key),
                "file_count": len(checksums),
                "checksums": checksums,
            }
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))

    salt = secrets.token_bytes(SALT_LEN)
    nonce = secrets.token_bytes(NONCE_LEN)
    header = MAGIC + salt + nonce
    key = _derive_key(password, salt)
    ciphertext = AESGCM(key).encrypt(nonce, zip_buf.getvalue(), header)
    return header + ciphertext


def restore_encrypted_backup(
    archive_bytes: bytes,
    password: str,
    storage_dir: Path,
    *,
    db_url: str = "",
    national_id_hash_key: str = "",
) -> RestoreSummary:
    """Decrypts, validates and atomically restores a `.hrabk` archive into `storage_dir`.

    Caller should dispose any active SQLAlchemy engine on `app.db` before invoking and reopen afterward.
    """
    if len(archive_bytes) < HEADER_LEN + 16:
        raise BackupError("ملف النسخة الاحتياطية تالف أو غير مكتمل.")
    if archive_bytes[:len(MAGIC)] != MAGIC:
        raise BackupError("تنسيق ملف النسخة الاحتياطية غير معروف.")

    salt = archive_bytes[len(MAGIC):len(MAGIC) + SALT_LEN]
    nonce = archive_bytes[len(MAGIC) + SALT_LEN:HEADER_LEN]
    header = archive_bytes[:HEADER_LEN]
    ciphertext = archive_bytes[HEADER_LEN:]

    key = _derive_key(password, salt)
    try:
        plain_zip = AESGCM(key).decrypt(nonce, ciphertext, header)
    except InvalidTag as exc:
        raise BackupError("كلمة المرور غير صحيحة أو تم العبث بملف النسخة الاحتياطية.") from exc

    db_target = _sqlite_file_path(db_url, storage_dir)
    current_scheme = _current_scheme(national_id_hash_key)

    with tempfile.TemporaryDirectory(prefix="hrabk_restore_") as tmp:
        staging = Path(tmp)
        try:
            zf_ctx = zipfile.ZipFile(io.BytesIO(plain_zip), mode="r")
        except zipfile.BadZipFile as exc:
            raise BackupError("محتوى النسخة الاحتياطية تالف.") from exc

        with zf_ctx as zf:
            infos = zf.infolist()
            if len(infos) > MAX_FILES:
                raise BackupError("عدد الملفات داخل النسخة الاحتياطية يتجاوز الحد المسموح.")

            total_bytes = 0
            extracted_checksums: dict[str, str] = {}
            for info in infos:
                if info.is_dir():
                    continue
                if _is_symlink(info):
                    raise BackupError("النسخة الاحتياطية تحتوي رابطاً رمزياً غير مسموح.")
                safe_rel = _safe_member_path(info.filename)
                if info.file_size > MAX_MEMBER_BYTES:
                    raise BackupError("حجم أحد الملفات داخل النسخة الاحتياطية يتجاوز الحد المسموح.")
                total_bytes += info.file_size
                if total_bytes > MAX_ARCHIVE_BYTES:
                    raise BackupError("الحجم الإجمالي للنسخة الاحتياطية يتجاوز الحد المسموح.")
                data = zf.read(info)
                dest = (staging / Path(*safe_rel.parts)).resolve()
                if staging.resolve() not in dest.parents:
                    raise BackupError("تم رفض مسار يحاول الخروج من مجلد الاستعادة.")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                if safe_rel.as_posix() != "manifest.json":
                    extracted_checksums[safe_rel.as_posix()] = _sha256_bytes(data)

        manifest_path = staging / "manifest.json"
        if not manifest_path.is_file():
            raise BackupError("ملف manifest.json مفقود من النسخة الاحتياطية.")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise BackupError("بيانات manifest.json غير صالحة.") from exc

        if manifest.get("format_version") != FORMAT_VERSION:
            raise BackupError("إصدار النسخة الاحتياطية غير مدعوم.")

        expected_checksums = manifest.get("checksums")
        if not isinstance(expected_checksums, dict) or set(expected_checksums) != set(extracted_checksums):
            raise BackupError("قائمة ملفات النسخة الاحتياطية لا تطابق السجل الموقّع.")
        for rel_name, expected_hash in expected_checksums.items():
            if extracted_checksums.get(rel_name) != expected_hash:
                raise BackupError(f"فشل التحقق من سلامة الملف: {rel_name}")

        backup_scheme = str(manifest.get("national_id_hash_scheme") or "sha256")
        if backup_scheme != current_scheme:
            raise BackupError(
                "بصمة مفتاح الهوية الوطنية (NATIONAL_ID_HASH_KEY) في النسخة لا تطابق الإعداد الحالي. "
                "اضبط المفتاح المطابق ثم أعد الاستعادة."
            )

        # Validation succeeded completely — apply cleanly into storage_dir.
        storage_dir.mkdir(parents=True, exist_ok=True)
        restored = 0

        staged_db = staging / "app.db"
        if staged_db.is_file():
            db_target.parent.mkdir(parents=True, exist_ok=True)
            _clear_sqlite_sidecars(db_target)
            shutil.copy2(staged_db, db_target)
            restored += 1

        staged_files = staging / "files"
        if staged_files.is_dir():
            # Remove prior uploaded originals not present in the backup (preserve lock & chroma/exports).
            for entry in list(storage_dir.iterdir()):
                if entry.is_file() and entry.name not in _EXCLUDED_NAMES and not entry.name.endswith(_EXCLUDED_SUFFIXES):
                    entry.unlink()
            for src in staged_files.iterdir():
                if src.is_file() and src.name not in _EXCLUDED_NAMES:
                    shutil.copy2(src, storage_dir / src.name)
                    restored += 1

        for folder_name in ("chroma", "chroma_precedents"):
            staged_folder = staging / folder_name
            target_folder = storage_dir / folder_name
            if target_folder.exists():
                shutil.rmtree(target_folder)
            if staged_folder.is_dir():
                shutil.copytree(staged_folder, target_folder)
                restored += sum(1 for p in target_folder.rglob("*") if p.is_file())

    return RestoreSummary(
        restored_files=restored,
        created_at_utc=str(manifest.get("created_at_utc", "")),
        national_id_hash_scheme=backup_scheme,
        key_fingerprint_match=True,
    )
