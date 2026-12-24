"""Local password/PIN lock and idle-timeout session manager (stdlib only, zero new tables).

Stores only a Scrypt hash, salt and timeout settings in `<storage_dir>/.local_lock.json` — never a plaintext password.
Session tokens live in memory only, so restarting the app always requires unlocking again.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

LOCK_FILENAME = ".local_lock.json"
MIN_PASSWORD_CHARS = 6
MIN_IDLE_MINUTES = 1
MAX_IDLE_MINUTES = 120
DEFAULT_IDLE_MINUTES = 15

SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
DKLEN = 32

MAX_FREE_ATTEMPTS = 5
BASE_BACKOFF_SECONDS = 30.0
MAX_BACKOFF_SECONDS = 300.0


class LockError(ValueError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class LockStatus:
    configured: bool
    unlocked: bool
    idle_timeout_minutes: int
    seconds_remaining: int | None
    locked_until_seconds: int = 0


def _scrypt_hex(password: str, salt: bytes, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> str:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=DKLEN).hex()


class LocalLockManager:
    def __init__(self, storage_dir: Path, *, clock=time.monotonic, wall_clock=time.time):
        self.storage_dir = storage_dir
        self._path = storage_dir / LOCK_FILENAME
        self._clock = clock
        self._wall = wall_clock
        self._mu = threading.Lock()
        self._sessions: dict[str, float] = {}   # token -> last_activity monotonic seconds

    def _read(self) -> dict | None:
        if not self._path.is_file():
            return None
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("scrypt_hash") and data.get("salt") else None

    def _write(self, data: dict) -> None:
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self._path)

    def _verify_record(self, record: dict, password: str) -> bool:
        try:
            salt = bytes.fromhex(str(record["salt"]))
            expected = str(record["scrypt_hash"])
            n = int(record.get("n", SCRYPT_N))
            r = int(record.get("r", SCRYPT_R))
            p = int(record.get("p", SCRYPT_P))
        except (KeyError, ValueError):
            return False
        actual = _scrypt_hex(password, salt, n=n, r=r, p=p)
        return hmac.compare_digest(actual, expected)

    def _prune_expired(self, timeout_seconds: float) -> None:
        now = self._clock()
        expired = [tok for tok, last in self._sessions.items() if (now - last) >= timeout_seconds]
        for tok in expired:
            del self._sessions[tok]

    def _backoff_remaining(self, record: dict) -> int:
        locked_until = float(record.get("locked_until_wall", 0.0) or 0.0)
        rem = locked_until - self._wall()
        return int(rem + 0.999) if rem > 0 else 0

    def is_configured(self) -> bool:
        with self._mu:
            return self._read() is not None

    def status(self, token: str | None = None) -> LockStatus:
        with self._mu:
            record = self._read()
            if record is None:
                return LockStatus(
                    configured=False,
                    unlocked=True,
                    idle_timeout_minutes=DEFAULT_IDLE_MINUTES,
                    seconds_remaining=None,
                    locked_until_seconds=0,
                )
            idle_min = int(record.get("idle_timeout_minutes", DEFAULT_IDLE_MINUTES))
            timeout_sec = idle_min * 60.0
            self._prune_expired(timeout_sec)
            backoff = self._backoff_remaining(record)
            if token and token in self._sessions:
                elapsed = self._clock() - self._sessions[token]
                return LockStatus(
                    configured=True,
                    unlocked=True,
                    idle_timeout_minutes=idle_min,
                    seconds_remaining=max(0, int(timeout_sec - elapsed)),
                    locked_until_seconds=backoff,
                )
            return LockStatus(
                configured=True,
                unlocked=False,
                idle_timeout_minutes=idle_min,
                seconds_remaining=0,
                locked_until_seconds=backoff,
            )

    def setup(
        self,
        password: str,
        *,
        idle_timeout_minutes: int = DEFAULT_IDLE_MINUTES,
        current_password: str | None = None,
    ) -> tuple[str, int]:
        if not password or len(password) < MIN_PASSWORD_CHARS:
            raise LockError(422, f"رمز القفل أو كلمة المرور يجب ألا تقل عن {MIN_PASSWORD_CHARS} خانات.")
        if not (MIN_IDLE_MINUTES <= idle_timeout_minutes <= MAX_IDLE_MINUTES):
            raise LockError(422, f"مهلة الخمول يجب أن تكون بين {MIN_IDLE_MINUTES} و{MAX_IDLE_MINUTES} دقيقة.")

        with self._mu:
            existing = self._read()
            if existing is not None:
                backoff = self._backoff_remaining(existing)
                if backoff > 0:
                    raise LockError(429, f"تم تعليق المحاولات مؤقتاً. حاول بعد {backoff} ثانية.")
                if not current_password or not self._verify_record(existing, current_password):
                    self._record_failure(existing)
                    raise LockError(401, "كلمة المرور الحالية غير صحيحة.")

            salt = secrets.token_bytes(16)
            record = {
                "version": 1,
                "salt": salt.hex(),
                "scrypt_hash": _scrypt_hex(password, salt),
                "n": SCRYPT_N,
                "r": SCRYPT_R,
                "p": SCRYPT_P,
                "idle_timeout_minutes": int(idle_timeout_minutes),
                "failed_attempts": 0,
                "locked_until_wall": 0.0,
                "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            }
            self._write(record)
            self._sessions.clear()
            token = secrets.token_urlsafe(32)
            self._sessions[token] = self._clock()
            return token, int(idle_timeout_minutes)

    def _record_failure(self, record: dict) -> None:
        fails = int(record.get("failed_attempts", 0)) + 1
        record["failed_attempts"] = fails
        if fails >= MAX_FREE_ATTEMPTS:
            exponent = min(fails - MAX_FREE_ATTEMPTS, 4)
            delay = min(BASE_BACKOFF_SECONDS * (2 ** exponent), MAX_BACKOFF_SECONDS)
            record["locked_until_wall"] = self._wall() + delay
        self._write(record)

    def unlock(self, password: str) -> tuple[str, int]:
        with self._mu:
            record = self._read()
            if record is None:
                return secrets.token_urlsafe(32), DEFAULT_IDLE_MINUTES
            backoff = self._backoff_remaining(record)
            if backoff > 0:
                raise LockError(429, f"تم تعليق المحاولات مؤقتاً. حاول بعد {backoff} ثانية.")
            if not password or not self._verify_record(record, password):
                self._record_failure(record)
                raise LockError(401, "رمز القفل أو كلمة المرور غير صحيحة.")
            record["failed_attempts"] = 0
            record["locked_until_wall"] = 0.0
            self._write(record)
            idle_min = int(record.get("idle_timeout_minutes", DEFAULT_IDLE_MINUTES))
            token = secrets.token_urlsafe(32)
            self._sessions[token] = self._clock()
            return token, idle_min

    def validate_and_touch(self, token: str | None) -> bool:
        """Returns True if unlocked (or no lock configured) and refreshes idle timer."""
        with self._mu:
            record = self._read()
            if record is None:
                return True
            idle_min = int(record.get("idle_timeout_minutes", DEFAULT_IDLE_MINUTES))
            self._prune_expired(idle_min * 60.0)
            if not token or token not in self._sessions:
                return False
            self._sessions[token] = self._clock()
            return True

    def lock(self, token: str | None = None) -> None:
        with self._mu:
            if token:
                self._sessions.pop(token, None)
            else:
                self._sessions.clear()

    def disable(self, current_password: str) -> None:
        with self._mu:
            record = self._read()
            if record is None:
                return
            backoff = self._backoff_remaining(record)
            if backoff > 0:
                raise LockError(429, f"تم تعليق المحاولات مؤقتاً. حاول بعد {backoff} ثانية.")
            if not current_password or not self._verify_record(record, current_password):
                self._record_failure(record)
                raise LockError(401, "كلمة المرور الحالية غير صحيحة.")
            if self._path.exists():
                self._path.unlink()
            self._sessions.clear()
