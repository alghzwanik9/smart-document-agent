"""Keeps national IDs out of every place that must never hold one in plain text: vector metadata, logs, model prompts.

A national ID is stored only as the sha256 `national_id_hash` of `PersonRecord`. Anything else that may quote one passes
through here first: `redact_national_ids` replaces it, `looks_like_national_id` lets a caller leave the value out.
"""
from __future__ import annotations

import re

REDACTED = "[هوية]"

# A Saudi national ID or iqama: ten digits, the first a 1 or a 2. Separators inside it ('1 234 567 890') do not hide it.
_NATIONAL_ID = re.compile(r"(?<![\d٠-٩۰-۹])[12١٢۱۲](?:[\s\-]?[\d٠-٩۰-۹]){9}(?![\d٠-٩۰-۹])")
_NATIONAL_ID_FIELDS = frozenset({"national_id", "national_id_number", "id_number", "iqama", "iqama_number"})


def redact_national_ids(text: str | None) -> str:
    """`text` with every national ID replaced by a marker; None and blank come back as an empty string."""
    return _NATIONAL_ID.sub(REDACTED, text) if text else ""


def looks_like_national_id(value: str | None) -> bool:
    """True when `value` is, or quotes, a national ID (Arabic-Indic digits included)."""
    return bool(value) and _NATIONAL_ID.search(value) is not None


def is_national_id_field(field_name: str | None) -> bool:
    return (field_name or "").strip().lower() in _NATIONAL_ID_FIELDS
