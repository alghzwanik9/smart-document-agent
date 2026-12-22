"""Keeps national IDs out of every place that must never hold one in plain text: vector metadata, logs, model prompts.

A national ID is stored only as the `national_id_hash` of `PersonRecord` (and of an intake draft). Anything else that may
quote one passes through here first: `redact_national_ids` replaces it, `looks_like_national_id` lets a caller leave the
value out.

The hash is `HMAC-SHA256(NATIONAL_ID_HASH_KEY, sha256(id))` when the key is set, the bare `sha256(id)` when it is not. Ten
digits can be guessed from a bare sha256 in minutes; without the key they cannot. Wrapping the sha256, instead of keying
the ID itself, lets a database of bare hashes be moved to the key without knowing a single ID.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
from urllib.parse import quote, unquote_plus

REDACTED = "[هوية]"
LOG_REDACTED = "[redacted-id]"      # ASCII: a console that cannot encode Arabic (cp1252) would otherwise drop the line

# A Saudi national ID or iqama: ten digits, the first a 1 or a 2. Separators inside it ('1 234 567 890') do not hide it.
_NATIONAL_ID = re.compile(r"(?<![\d٠-٩۰-۹])[12١٢۱۲](?:[\s\-]?[\d٠-٩۰-۹]){9}(?![\d٠-٩۰-۹])")
_NATIONAL_ID_FIELDS = frozenset({"national_id", "national_id_number", "id_number", "iqama", "iqama_number"})


def redact_national_ids(text: str | None) -> str:
    """`text` with every national ID replaced by a marker; None and blank come back as an empty string."""
    return _NATIONAL_ID.sub(REDACTED, text) if text else ""


def looks_like_national_id(value: str | None) -> bool:
    """True when `value` is, or quotes, a national ID (Arabic-Indic digits included)."""
    return bool(value) and _NATIONAL_ID.search(value) is not None


NATIONAL_ID_HASH = re.compile(r"[0-9a-f]{64}")


NATIONAL_ID_KEY_INFO = "national_id_hash_key"     # where `Database` puts the key in each session's `info`


def wrap_national_id_hash(digest: str, key: str) -> str:
    """A bare sha256 of an ID turned into the keyed hash (unchanged without a key). The startup migration uses it alone."""
    return hmac.new(key.encode("utf-8"), digest.encode("ascii"), hashlib.sha256).hexdigest() if key else digest


def hash_national_id(value: str | None, key: str = "") -> str | None:
    """The hash a national ID is stored and matched by (`PersonRecord.national_id_hash`); None for a blank value."""
    text = (value or "").strip()
    return wrap_national_id_hash(hashlib.sha256(text.encode("utf-8")).hexdigest(), key) if text else None


def hash_national_id_for(session, value: str | None) -> str | None:
    """`hash_national_id` with the key of the database `session` belongs to: a hash only means something next to the
    hashes it is compared with."""
    return hash_national_id(value, session.info.get(NATIONAL_ID_KEY_INFO, ""))


def national_id_key_fingerprint(key: str) -> str:
    """A short check value for `key`, kept in the database so a changed or missing key is caught at startup instead of
    silently failing every match. It reveals nothing usable of a random key of 32+ characters."""
    return hmac.new(key.encode("utf-8"), b"national-id-hash-key-check", hashlib.sha256).hexdigest()[:16]


def is_national_id_field(field_name: str | None) -> bool:
    return (field_name or "").strip().lower() in _NATIONAL_ID_FIELDS


def redact_request_target(target: str) -> str:
    """A request path with its query string, as an access log would print it, with any national ID in it replaced. It is
    looked for after URL decoding (Arabic-Indic digits and `+` or `%20` separators included); a target without one comes
    back exactly as it came."""
    decoded = unquote_plus(target)
    redacted = _NATIONAL_ID.sub(LOG_REDACTED, decoded)
    if redacted == decoded:
        return target
    # Encoded again: decoded text could forge a log line (newline) or be an Arabic one a cp1252 console cannot print.
    return quote(" ".join(redacted.splitlines()), safe="/?&=:[]-_.~,;@+")


class RedactAccessLog(logging.Filter):
    """For the `uvicorn.access` logger: its record carries `(client, method, full_path, http_version, status)`, and the
    full path holds the query string, so `GET /yahya/search?q=<national id>` would write the ID into the log."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            record.args = (*args[:2], redact_request_target(args[2]), *args[3:])
        return True


def protect_access_log() -> None:
    """Puts `RedactAccessLog` on the uvicorn access logger once (idempotent: `create_app` may run many times)."""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactAccessLog) for f in access.filters):
        access.addFilter(RedactAccessLog())
