"""One-off migration: `python -m feedback_loop.backfill_domain [DOMAIN]` (run from `backend/`, default domain PAY).
Gives the corrections recorded before domains existed a domain, so the strict domain filter offers them again."""
from __future__ import annotations

import sys

from core.config import load_settings
from feedback_loop.chroma_db import CorrectionStore


def main(argv: list[str]) -> int:
    domain = argv[0].strip().upper() if argv else "PAY"
    updated = CorrectionStore(load_settings().chroma_dir).backfill_domain(domain)
    print(f"{updated} correction(s) without a domain set to {domain}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
