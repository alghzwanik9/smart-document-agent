"""YMG System API Router.
Protected by X-API-Key authentication.
Provides:
- POST /yahya/intake/evaluate (deterministic intake routing)
- GET /yahya/review-queue (documents sent to human_review that no person has acted on yet)
- POST /yahya/cases (case registration with initial EV-001)
- GET /yahya/cases/{case_id} (case details with events and relations)
- POST /yahya/cases/{case_id}/events (append-only event addition)
- POST /yahya/cases/{case_id}/close (status -> CLS with a STATUS_CHANGE event; the case then enters the closed_cases RAG)
- POST /yahya/cases/{case_id}/reopen (CLS -> ANL/WAI with a STATUS_CHANGE event; the case leaves the closed_cases RAG)
- POST /yahya/cases/{case_id}/relations (case relationships)
- GET /yahya/search (hierarchical tree search PER -> CASE -> EV)
- GET /yahya/sync-export (append-only sync summary in JSON or Markdown)
"""
from __future__ import annotations

from datetime import datetime, timezone
import random
import time
from typing import Callable, Iterator, Literal, TypeVar
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, joinedload

from core.schemas import (
    CaseCreateRequest,
    CaseCloseRequest,
    CaseDetailOut,
    CaseEventCreateRequest,
    CaseEventOut,
    CaseOut,
    CaseRelationCreateRequest,
    CaseRelationOut,
    CaseReopenRequest,
    IntakeEvaluationRequest,
    IntakeEvaluationResult,
    PersonOut,
    PolicyDecision,
    ReviewQueueItemOut,
    SlaAlertOut,
    YahyaHierarchyOut,
)
from core.security import require_api_key
from database.models import (
    Document,
    DocumentIntakeDraft,
    CaseEvent,
    CaseRecord,
    CaseRelation,
    PersonRecord,
)
from services.precedents import sync_closed_cases
from services.privacy import hash_national_id_for
from services.intake_matcher import (
    calculate_statutory_priority,
    evaluate_intake,
    generate_case_id,
    generate_person_id,
    new_case_event,
    validate_case_status,
    validate_relation_type,
)

router = APIRouter(dependencies=[Depends(require_api_key)])
_T = TypeVar("_T")


def _execute_with_retry(session: Session, fn: Callable[[bool], _T], max_attempts: int = 8) -> _T:
    """Retry transactional Yahya writes on IntegrityError or SQLite lock contention."""
    resync = False
    for attempt in range(max_attempts):
        try:
            return fn(resync)
        except IntegrityError as exc:
            session.rollback()
            resync = True
            if attempt == max_attempts - 1:
                raise HTTPException(status_code=409, detail="Concurrent conflict while generating ID") from exc
            time.sleep(random.uniform(0.005, 0.025))
        except OperationalError as exc:
            session.rollback()
            if attempt == max_attempts - 1:
                raise HTTPException(status_code=503, detail="Database busy, please retry") from exc
            time.sleep(random.uniform(0.005, 0.03))
    raise HTTPException(status_code=500, detail="Unexpected retry exhaustion")


def get_session(request: Request) -> Iterator[Session]:
    session = request.app.state.db.session()
    try:
        yield session
    finally:
        session.close()


@router.post("/intake/evaluate", response_model=IntakeEvaluationResult)
def evaluate_intake_endpoint(
    body: IntakeEvaluationRequest,
    session: Session = Depends(get_session),
) -> IntakeEvaluationResult:
    """Evaluate intake data against existing records and return deterministic routing."""
    return evaluate_intake(session, body)


@router.post("/cases", status_code=201, response_model=CaseOut)
def create_case_endpoint(
    body: CaseCreateRequest,
    session: Session = Depends(get_session),
) -> CaseRecord:
    """Register a new case under an existing or new person record, with initial EV-001 event."""
    def _op(resync: bool) -> CaseRecord:
        per_id = body.per_id
        if per_id:
            person = session.get(PersonRecord, per_id)
            if person is None:
                raise HTTPException(status_code=404, detail="Person record not found")
        else:
            # Check if person already exists by employee_number, national_id, or name
            eval_res = evaluate_intake(
                session,
                IntakeEvaluationRequest(
                    employee_number=body.employee_number,
                    full_name=body.full_name or "موظف غير مسمى",
                    national_id=body.national_id,
                    national_id_hash=body.national_id_hash,
                    subject=body.subject,
                    reference_number=body.reference_number,
                    monetary_amount=body.monetary_amount,
                    domain=body.domain,
                ),
            )
            if eval_res.person is not None:
                per_id = eval_res.person.per_id
            else:
                # Create new person
                per_id = generate_person_id(session, resync=resync)
                nid_hash = hash_national_id_for(session, body.national_id) or body.national_id_hash
                person = PersonRecord(
                    per_id=per_id,
                    employee_number=body.employee_number.strip() if body.employee_number else None,
                    full_name=(body.full_name or "موظف جديد").strip(),
                    national_id_hash=nid_hash,
                )
                session.add(person)
                session.flush()

        case_id = generate_case_id(session, domain=body.domain, resync=resync)
        case = CaseRecord(
            case_id=case_id,
            per_id=per_id,
            subject=body.subject.strip(),
            domain=body.domain,
            status=body.status,
            priority=body.priority,
            statutory_deadline=body.statutory_deadline,
            reference_number=body.reference_number.strip() if body.reference_number else None,
            monetary_amount=body.monetary_amount,
            document_id=body.document_id,
        )
        session.add(case)
        session.flush()

        # Create initial EV-001 event
        initial_desc = body.initial_event_description or "تسجيل وقيد المعاملة في نظام YMG"
        session.add(new_case_event(
            session, case_id,
            event_type="INTAKE",
            description=initial_desc,
            new_value=body.status,
            reason="قيد المعاملة الواردة",
            actor=body.actor,
            confidence=body.confidence,
            policy_version=body.policy_version,
            document_id=body.document_id,
            resync=resync,
        ))
        session.commit()
        session.refresh(case)
        return case

    return _execute_with_retry(session, _op)


@router.get("/cases/sla-alerts", response_model=list[SlaAlertOut])
def get_sla_alerts(
    max_days: int = Query(2, ge=0, le=365),
    session: Session = Depends(get_session),
) -> list[SlaAlertOut]:
    """Return non-closed cases whose statutory deadline yields P1 or <= max_days business days remaining."""
    open_cases = session.scalars(
        select(CaseRecord)
        .options(joinedload(CaseRecord.person))
        .where(
            CaseRecord.status != "CLS",
            CaseRecord.statutory_deadline.is_not(None),
        )
    ).all()

    alerts: list[SlaAlertOut] = []
    for case in open_cases:
        computed_prio, days_remaining = calculate_statutory_priority(case.statutory_deadline)
        if computed_prio == "P1" or (days_remaining is not None and days_remaining <= max_days):
            alerts.append(
                SlaAlertOut(
                    case_id=case.case_id,
                    per_id=case.per_id,
                    person_name=case.person.full_name if case.person else None,
                    subject=case.subject,
                    domain=case.domain,
                    status=case.status,
                    priority=case.priority,
                    computed_priority=computed_prio,
                    business_days_remaining=days_remaining,
                    statutory_deadline=case.statutory_deadline,
                    reference_number=case.reference_number,
                    created_at=case.created_at,
                )
            )

    alerts.sort(
        key=lambda a: (
            a.business_days_remaining if a.business_days_remaining is not None else 999999,
            a.case_id,
        )
    )
    return alerts


@router.get("/review-queue", response_model=list[ReviewQueueItemOut])
def get_review_queue(
    limit: int = Query(50, ge=1, le=200),
    session: Session = Depends(get_session),
) -> list[ReviewQueueItemOut]:
    """Documents the policy gate sent to `human_review` that no person has acted on yet, oldest first. A document leaves
    the queue once any human event (a case opened from it, a link, a correction request) carries its `document_id`."""
    acted_on = select(CaseEvent.id).where(CaseEvent.document_id == DocumentIntakeDraft.document_id,
                                          CaseEvent.actor == "human")
    rows = session.execute(
        select(DocumentIntakeDraft, Document)
        .join(Document, Document.id == DocumentIntakeDraft.document_id)
        .where(DocumentIntakeDraft.policy_json.contains('"human_review"'), ~acted_on.exists())
        .order_by(DocumentIntakeDraft.created_at, DocumentIntakeDraft.id)
    ).all()
    queue: list[ReviewQueueItemOut] = []
    for draft, document in rows:
        policy = PolicyDecision.model_validate_json(draft.policy_json)
        if policy.path != "human_review":
            continue
        queue.append(ReviewQueueItemOut(
            document_id=document.id, filename=document.filename, domain=draft.domain, subject=draft.subject,
            full_name=draft.full_name, monetary_amount=draft.monetary_amount, confidence=draft.confidence,
            ocr_confidence=document.ocr_confidence, review_flag=document.review_flag,
            policy_version=policy.policy_version, reasons=policy.reasons,
            recommended_action=policy.recommended_action, created_at=draft.created_at))
    return queue[:limit]


@router.get("/cases/{case_id}", response_model=CaseDetailOut)
def get_case_detail(
    case_id: str,
    session: Session = Depends(get_session),
) -> CaseDetailOut:
    """Retrieve full case details, history of events, and relations."""
    case = session.scalar(
        select(CaseRecord)
        .options(
            joinedload(CaseRecord.person),
            joinedload(CaseRecord.events),
            joinedload(CaseRecord.outgoing_relations),
            joinedload(CaseRecord.incoming_relations),
        )
        .where(CaseRecord.case_id == case_id)
    )
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    return CaseDetailOut.model_validate(case)


@router.post("/cases/{case_id}/events", status_code=201, response_model=CaseEventOut)
def add_case_event(
    case_id: str,
    body: CaseEventCreateRequest,
    session: Session = Depends(get_session),
) -> CaseEvent:
    """Append a new sequential event (EV-xxx) to an existing case."""
    def _op(resync: bool) -> CaseEvent:
        case = session.get(CaseRecord, case_id)
        if case is None:
            raise HTTPException(status_code=404, detail="Case not found")

        event = new_case_event(
            session, case_id,
            event_type=body.event_type,
            description=body.description,
            old_value=body.old_value,
            new_value=body.new_value,
            reason=body.reason,
            actor=body.actor,
            confidence=body.confidence,
            policy_version=body.policy_version,
            document_id=body.document_id if body.document_id is not None else case.document_id,
            resync=resync,
        )
        session.add(event)
        session.commit()
        session.refresh(event)
        return event

    return _execute_with_retry(session, _op)


@router.post("/cases/{case_id}/close", response_model=CaseOut)
def close_case(
    case_id: str,
    body: CaseCloseRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> CaseRecord:
    """Close a case (status CLS): stores the reason, appends a stamped STATUS_CHANGE event, then indexes the case as a
    precedent. A failure of the precedent index never undoes the close (the next draft re-syncs it)."""
    def _op(resync: bool) -> CaseRecord:
        case = session.get(CaseRecord, case_id)
        if case is None:
            raise HTTPException(status_code=404, detail="Case not found")
        if case.status == "CLS":
            raise HTTPException(status_code=409, detail="Case is already closed")

        reason = body.reason.strip()
        if not reason:      # the closing reason becomes the precedent text: blank is as bad as missing
            raise HTTPException(status_code=422, detail="A closing reason is required")
        previous = case.status
        case.status = "CLS"
        case.close_reason = reason
        session.add(new_case_event(
            session, case_id,
            event_type="STATUS_CHANGE",
            description=f"إغلاق المعاملة: {reason}",
            old_value=previous,
            new_value="CLS",
            reason=reason,
            actor=body.actor,
            document_id=body.document_id if body.document_id is not None else case.document_id,
            resync=resync,
        ))
        session.commit()
        session.refresh(case)
        return case

    case = _execute_with_retry(session, _op)
    sync_closed_cases(session, request.app.state.precedents)
    return case


@router.post("/cases/{case_id}/reopen", response_model=CaseOut)
def reopen_case(
    case_id: str,
    body: CaseReopenRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> CaseRecord:
    """Reopen a closed case (CLS -> ANL or WAI): appends a stamped STATUS_CHANGE event, clears the close reason, then
    takes the case out of the precedent index. A failure of the index never undoes the reopening."""
    def _op(resync: bool) -> CaseRecord:
        case = session.get(CaseRecord, case_id)
        if case is None:
            raise HTTPException(status_code=404, detail="Case not found")
        if case.status != "CLS":
            raise HTTPException(status_code=409, detail="Only a closed case can be reopened")

        reason = body.reason.strip()
        if not reason:
            raise HTTPException(status_code=422, detail="A reopening reason is required")
        case.status = body.status
        case.close_reason = None
        session.add(new_case_event(
            session, case_id,
            event_type="STATUS_CHANGE",
            description=f"إعادة فتح المعاملة: {reason}",
            old_value="CLS",
            new_value=body.status,
            reason=reason,
            actor=body.actor,
            document_id=body.document_id if body.document_id is not None else case.document_id,
            resync=resync,
        ))
        session.commit()
        session.refresh(case)
        return case

    case = _execute_with_retry(session, _op)
    sync_closed_cases(session, request.app.state.precedents)
    return case


@router.post("/cases/{case_id}/relations", status_code=201, response_model=CaseRelationOut)
def add_case_relation(
    case_id: str,
    body: CaseRelationCreateRequest,
    session: Session = Depends(get_session),
) -> CaseRelation:
    """Create a domain relation between two cases."""
    if not validate_relation_type(body.relation_type):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid relation_type. Allowed: {sorted(list(validate_relation_type.__globals__['RELATION_TYPES']))}",
        )

    source = session.get(CaseRecord, case_id)
    target = session.get(CaseRecord, body.target_case_id)
    if source is None or target is None:
        raise HTTPException(status_code=404, detail="Source or target case not found")

    relation = CaseRelation(
        source_case_id=case_id,
        target_case_id=body.target_case_id,
        relation_type=body.relation_type,
    )
    session.add(relation)
    session.commit()
    session.refresh(relation)
    return relation


@router.get("/search", response_model=list[YahyaHierarchyOut])
def search_hierarchy(
    q: str = Query(..., min_length=1),
    session: Session = Depends(get_session),
) -> list[YahyaHierarchyOut]:
    """Search by employee name, employee number, PER-xxxx, case_id, or reference number,
    and return the full hierarchical PER -> CASE -> EV tree.
    """
    term = f"%{q.strip()}%"

    # Match persons directly
    matched_person_ids = set(
        session.scalars(
            select(PersonRecord.per_id).where(
                or_(
                    PersonRecord.full_name.ilike(term),
                    PersonRecord.employee_number.ilike(term),
                    PersonRecord.per_id.ilike(term),
                )
            )
        ).all()
    )

    # Match cases and get their person IDs
    case_person_ids = session.scalars(
        select(CaseRecord.per_id).where(
            or_(
                CaseRecord.case_id.ilike(term),
                CaseRecord.subject.ilike(term),
                CaseRecord.reference_number.ilike(term),
            )
        )
    ).all()
    matched_person_ids.update(case_person_ids)

    if not matched_person_ids:
        return []

    persons = session.scalars(
        select(PersonRecord)
        .options(
            joinedload(PersonRecord.cases).joinedload(CaseRecord.events),
            joinedload(PersonRecord.cases).joinedload(CaseRecord.outgoing_relations),
            joinedload(PersonRecord.cases).joinedload(CaseRecord.incoming_relations),
        )
        .where(PersonRecord.per_id.in_(matched_person_ids))
    ).unique().all()

    result = []
    for p in persons:
        cases_out = [CaseDetailOut.model_validate(c) for c in p.cases]
        result.append(
            YahyaHierarchyOut(
                per_id=p.per_id,
                employee_number=p.employee_number,
                full_name=p.full_name,
                created_at=p.created_at,
                cases=cases_out,
            )
        )
    return result


@router.get("/sync-export")
def sync_export(
    format: Literal["json", "markdown"] = Query("json"),
    session: Session = Depends(get_session),
) -> Response:
    """Export the entire append-only registry and audit trail in JSON or Markdown format."""
    persons = session.scalars(
        select(PersonRecord)
        .options(
            joinedload(PersonRecord.cases).joinedload(CaseRecord.events),
            joinedload(PersonRecord.cases).joinedload(CaseRecord.outgoing_relations),
        )
    ).unique().all()

    all_cases = session.scalars(
        select(CaseRecord).options(joinedload(CaseRecord.events))
    ).unique().all()

    exported_at = datetime.now(timezone.utc).isoformat()

    if format == "json":
        data = {
            "exported_at": exported_at,
            "system": "YMG System",
            "persons_count": len(persons),
            "cases_count": len(all_cases),
            "persons": [
                {
                    "per_id": p.per_id,
                    "employee_number": p.employee_number,
                    "full_name": p.full_name,
                    "created_at": p.created_at.isoformat(),
                    "cases": [
                        {
                            "case_id": c.case_id,
                            "subject": c.subject,
                            "domain": c.domain,
                            "status": c.status,
                            "priority": c.priority,
                            "statutory_deadline": c.statutory_deadline.isoformat() if c.statutory_deadline else None,
                            "reference_number": c.reference_number,
                            "monetary_amount": c.monetary_amount,
                            "events": [
                                {
                                    "ev_id": e.ev_id,
                                    "event_type": e.event_type,
                                    "description": e.description,
                                    "old_value": e.old_value,
                                    "new_value": e.new_value,
                                    "reason": e.reason,
                                    "actor": e.actor,
                                    "confidence": e.confidence,
                                    "policy_version": e.policy_version,
                                    "document_id": e.document_id,
                                    "created_at": e.created_at.isoformat(),
                                }
                                for e in c.events
                            ],
                        }
                        for c in p.cases
                    ],
                }
                for p in persons
            ],
            "cases": [
                {
                    "case_id": c.case_id,
                    "per_id": c.per_id,
                    "subject": c.subject,
                    "status": c.status,
                    "priority": c.priority,
                    "events_count": len(c.events),
                }
                for c in all_cases
            ],
        }
        return Response(content=__import__("json").dumps(data, ensure_ascii=False, indent=2), media_type="application/json")

    # Format Markdown
    lines = [
        "# سجل نظام YMG",
        f"**تاريخ التصدير**: {exported_at}",
        f"**إجمالي ملفات الموظفين (PER)**: {len(persons)}",
        f"**إجمالي المعاملات المقيدة (CASE)**: {len(all_cases)}",
        "",
        "---",
        "",
    ]
    for p in persons:
        lines.append(f"## ملف الموظف: {p.full_name} (`{p.per_id}`)")
        lines.append(f"- **الرقم الوظيفي**: {p.employee_number or 'غير مسجل'}")
        lines.append(f"- **تاريخ التسجيل**: {p.created_at.strftime('%Y-%m-%d %H:%M:%S UTC')}")
        lines.append(f"- **عدد المعاملات**: {len(p.cases)}")
        lines.append("")
        for c in p.cases:
            lines.append(f"### معاملة: `{c.case_id}` — {c.subject}")
            lines.append(f"- **النطاق**: {c.domain} | **الحالة**: {c.status} | **الأولوية**: {c.priority}")
            if c.reference_number:
                lines.append(f"- **رقم المرجع**: {c.reference_number}")
            if c.monetary_amount is not None:
                lines.append(f"- **المبلغ المالي**: {c.monetary_amount:,.2f} ريال")
            lines.append("")
            lines.append("#### سجل الأحداث والتدقيق (Append-Only Events):")
            lines.append("| المعرف | النوع | البيان | القيمة السابقة | القيمة الجديدة | السبب | التاريخ |")
            lines.append("|---|---|---|---|---|---|---|")
            for e in c.events:
                old_v = e.old_value or "-"
                new_v = e.new_value or "-"
                reason = e.reason or "-"
                lines.append(
                    f"| `{e.ev_id}` | {e.event_type} | {e.description} | {old_v} | {new_v} | {reason} | {e.created_at.strftime('%Y-%m-%d %H:%M')} |"
                )
            lines.append("")
        lines.append("---")
        lines.append("")

    md_text = "\n".join(lines)
    return Response(content=md_text, media_type="text/markdown; charset=utf-8")
