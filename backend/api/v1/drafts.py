"""Draft assistant API. Protected by X-API-Key.
- POST /drafts/generate: an Arabic review brief and a draft reply for a case (P1 SLA alert) or an intake draft (Yellow Path)

Read-only by construction: the registry (`case_records`, `case_events`) is never written here. What a draft proposes
happens only when a person does it through the YMG endpoints.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from drafting.draft_assistant import (context_for_case, context_for_document, find_precedents, generate_draft,
                                    read_only)
from api.v1.yahya_system import get_session
from core.schemas import DraftGenerateRequest, DraftResponseOut
from core.security import require_api_key
from services.precedents import sync_closed_cases

router = APIRouter(dependencies=[Depends(require_api_key)])


@router.post("/generate", response_model=DraftResponseOut)
def generate(body: DraftGenerateRequest, request: Request, session: Session = Depends(get_session)) -> DraftResponseOut:
    state = request.app.state
    read_only(session)
    try:
        context = context_for_case(session, body.case_id) if body.case_id else context_for_document(session, body.document_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    sync_closed_cases(session, state.precedents)
    precedents = find_precedents(state.precedents, context, state.settings.draft_precedents,
                                 state.settings.draft_max_distance)
    return generate_draft(context, precedents, state.draft_llm)
