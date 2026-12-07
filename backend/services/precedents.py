"""Keeps the precedent index equal to the set of closed cases (`status == "CLS"`) in SQLite. Reads SQLite, writes only the
index: a case that is reopened leaves it, a case that is closed enters it."""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from database.models import CaseRecord
from feedback_loop.case_precedents import CLOSED, MAX_RESOLUTION_CHARS, PrecedentStore, clip, digest

log = logging.getLogger("services.precedents")

SUMMARY_EVENTS = 2      # how many of the last events (the intake one excepted) say how the case ended


def resolution_summary(case: CaseRecord) -> str:
    """How a closed case ended: its close reason, then the descriptions of its last events."""
    last = [e for e in sorted(case.events, key=lambda e: e.id) if e.event_type != "INTAKE"][-SUMMARY_EVENTS:]
    parts = [case.close_reason or "", *(e.description for e in last)]
    return clip(" | ".join(part.strip() for part in parts if part and part.strip()), MAX_RESOLUTION_CHARS)


def sync_closed_cases(session: Session, store: PrecedentStore) -> int:
    """Brings the index in line with the closed cases and returns how many it holds. A failure of the index is logged by
    type only and leaves the caller with whatever the index already had."""
    try:
        closed = session.scalars(
            select(CaseRecord).options(selectinload(CaseRecord.events)).where(CaseRecord.status == CLOSED)
        ).all()
        indexed = store.indexed()
        wanted = set()
        for case in closed:
            wanted.add(case.case_id)
            summary = resolution_summary(case)
            subject = clip(case.subject, 300)
            if indexed.get(case.case_id) != digest(case.domain, subject, summary):
                store.upsert(case.case_id, case.domain, case.subject, summary)
        store.delete([case_id for case_id in indexed if case_id not in wanted])
        return len(wanted)
    except Exception as exc:    # the message can quote a subject
        log.error("The precedent index failed: %s", type(exc).__name__)
        return -1
