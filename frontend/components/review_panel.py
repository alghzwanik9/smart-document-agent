"""The human-review panel: why a case needs a person, a draft to read and edit, and the buttons that record a person's
decision. Nothing reaches the registry until one of the approval buttons is pressed, and then it is written as a human act."""
from __future__ import annotations

import streamlit as st

from utils import strings
from utils.api_client import ApiClient, ApiError, DraftRequest, ReviewAction, Unreachable


def reason_label(code: str) -> str:
    """The Arabic wording of a policy reason code; a code that is not known is shown as it is."""
    if code in strings.POLICY_REASON_LABELS:
        return strings.POLICY_REASON_LABELS[code]
    prefix, _, value = code.rpartition(":")
    template = strings.POLICY_REASON_PREFIX_LABELS.get(prefix)
    return template.format(value=value) if template else code


def event_reason(action: ReviewAction, recommended: ReviewAction, cited: list[str], link_target: str | None,
                 note: str) -> str:
    """What is written beside the event: the system's suggestion, the precedents behind it, and the reviewer's note."""
    parts = [strings.EVENT_REASON.format(action=strings.ACTION_LABELS[recommended])]
    if cited:
        parts.append(strings.EVENT_REASON_CITED.format(cited=", ".join(cited)))
    if link_target and action == "link_existing":
        parts.append(strings.EVENT_REASON_TARGET.format(target=link_target))
    if note.strip():
        parts.append(strings.EVENT_REASON_NOTE.format(note=note.strip()))
    return strings.EVENT_REASON_JOIN.join(parts)


def render_review_panel(
    client: ApiClient,
    *,
    key: str,
    request: DraftRequest,
    policy: dict | None = None,
    targets: list[dict] | None = None,
    intake: dict | None = None,
    document_id: int | None = None,
    case_id: str | None = None,
) -> None:
    """`case_id` makes it the panel of an existing case (a P1 alert): the decision is an event on that case. Without it,
    it is the panel of an intake: `targets` are the existing cases a document may be linked to, and `intake` is what a
    new case would be registered from."""
    draft_key, reply_key, result_key = f"{key}:draft", f"{key}:reply", f"{key}:result"
    with st.container(border=True):
        st.subheader(strings.REVIEW_TITLE)
        st.caption(strings.REVIEW_CAPTION)
        _render_why(policy, sla=case_id is not None)

        generate_label = strings.REVIEW_REFRESH if st.session_state.get(draft_key) else strings.REVIEW_GENERATE
        if st.button(generate_label, key=f"{key}:generate"):
            try:
                with st.spinner(strings.REVIEW_WAITING):
                    draft = client.generate_draft(request)
            except (Unreachable, ApiError) as err:
                st.error(strings.REVIEW_DRAFT_FAILED.format(reason=err))
            else:
                st.session_state[draft_key] = draft
                st.session_state[reply_key] = draft["draft_response_ar"]     # set before the editor below is created
                st.session_state.pop(result_key, None)
                st.rerun()      # the button now says "refresh", and the draft is drawn once, from the state

        draft = st.session_state.get(draft_key)
        if not draft:
            st.info(strings.REVIEW_NO_DRAFT)
            return
        _render_draft(draft, reply_key)

        if st.session_state.get(result_key):
            st.success(st.session_state[result_key])
            return
        _render_approval(client, key=key, draft=draft, result_key=result_key, targets=targets or [], intake=intake,
                         document_id=document_id, case_id=case_id)


def _render_why(policy: dict | None, *, sla: bool) -> None:
    if sla:
        st.markdown(f"**{strings.REVIEW_REASONS_HEADER}**")
        st.write(f"- {strings.REVIEW_SLA_REASON}")
        return
    if not policy:
        st.warning(strings.REVIEW_NO_POLICY)
        return
    st.markdown(f"**{strings.REVIEW_REASONS_HEADER}** — {strings.REVIEW_POLICY_VERSION.format(version=policy['policy_version'])}")
    for code in policy.get("reasons") or []:
        st.write(f"- {reason_label(code)}")


def _render_draft(draft: dict, reply_key: str) -> None:
    st.markdown(f"**{strings.REVIEW_BRIEF}**")
    st.write(draft["review_brief_ar"])
    st.markdown(f"**{strings.REVIEW_ACTION}**: {strings.ACTION_LABELS.get(draft['recommended_action'], draft['recommended_action'])}"
                f" — {strings.REVIEW_POLICY_VERSION.format(version=draft['policy_version'])}")
    cited = draft.get("cited_case_ids") or []
    st.markdown(f"**{strings.REVIEW_CITED}**")
    if cited:
        st.caption(strings.REVIEW_CITED_NOTE)
        for case_id in cited:
            st.write(f"- `{case_id}`")
    else:
        st.write(strings.REVIEW_NO_CITED)
    st.text_area(strings.REVIEW_REPLY, key=reply_key, height=220)
    st.caption(strings.REVIEW_REPLY_NOT_SAVED)


def _render_approval(client: ApiClient, *, key: str, draft: dict, result_key: str, targets: list[dict],
                     intake: dict | None, document_id: int | None, case_id: str | None) -> None:
    st.divider()
    st.markdown(f"**{strings.APPROVE_HEADER}**")
    recommended = draft["recommended_action"]
    cited = draft.get("cited_case_ids") or []

    # Where a link or a correction is recorded: the case itself for an alert, a chosen existing case for an intake.
    record_on: str | None = case_id
    if case_id is None and targets:
        record_on = st.selectbox(strings.APPROVE_TARGET, [t["case_id"] for t in targets], key=f"{key}:target",
                                 format_func=lambda cid: next(f"{t['case_id']} — {t['subject']}" for t in targets if t["case_id"] == cid))
    link_with: str | None = None
    if case_id is not None and cited:
        link_with = st.selectbox(strings.APPROVE_PRECEDENT, cited, key=f"{key}:precedent")
    note = st.text_input(strings.APPROVE_NOTE, key=f"{key}:note")

    # (action, label, possible?, why not)
    offered: list[tuple[ReviewAction, str, bool, str]] = []
    if case_id is None:
        offered.append(("link_existing", strings.APPROVE_LINK, record_on is not None, strings.APPROVE_NO_TARGET))
        offered.append(("open_new_case", strings.APPROVE_NEW, intake is not None, ""))
    else:
        offered.append(("link_existing", strings.APPROVE_LINK, link_with is not None, strings.APPROVE_NO_PRECEDENT))
    # With no case to record on, a correction request opens one in WAI from the intake.
    opens_waiting_case = record_on is None and intake is not None
    offered.append(("request_correction", strings.APPROVE_CORRECTION, record_on is not None or opens_waiting_case,
                    strings.APPROVE_NO_TARGET_CORRECTION))

    descriptions = {"link_existing": strings.EVENT_DESC_LINK, "open_new_case": strings.EVENT_DESC_NEW,
                    "request_correction": strings.EVENT_DESC_CORRECTION_NEW if opens_waiting_case
                    else strings.EVENT_DESC_CORRECTION}
    columns = st.columns(len(offered))
    for column, (action, label, possible, why_not) in zip(columns, offered):
        with column:
            pressed = st.button(label, key=f"{key}:approve:{action}", disabled=not possible,
                                type="primary" if action == recommended else "secondary")
            if not possible and why_not:
                st.caption(why_not)
        if not pressed:
            continue
        try:
            saved = client.approve_draft(
                action, policy_version=draft["policy_version"], description=descriptions[action],
                reason=event_reason(action, recommended, cited, link_with or record_on, note),
                case_id=record_on, intake=intake, document_id=document_id)
        except (Unreachable, ApiError, ValueError) as err:
            st.error(strings.APPROVE_FAILED.format(reason=err))
            return
        st.session_state[result_key] = (
            strings.APPROVE_SAVED_WAITING.format(case_id=saved["case_id"], per_id=saved["per_id"]) if action == "request_correction" and "per_id" in saved
            else strings.APPROVE_SAVED_CASE.format(case_id=saved["case_id"], per_id=saved["per_id"]) if action == "open_new_case"
            else strings.APPROVE_SAVED_EVENT.format(ev_id=saved["ev_id"], case_id=saved["case_id"]))
        st.rerun()
