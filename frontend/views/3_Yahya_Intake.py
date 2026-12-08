"""YMG System - Streamlit Governance & Intake View.
Domain layer:
1. Intake & Prioritization evaluation (NO_MATCH, SIMILAR_FOUND, SAME_PERSON_NEW_TOPIC).
2. Hierarchy Search (PER -> CASE -> EV).
3. Append-only Sync & Audit Export (Markdown & JSON).
4. Human review of Yellow Path intakes and P1 SLA alerts: a draft to read, then an explicit human approval. The review
   queue lists every Yellow Path document no person has acted on yet, wherever it was uploaded from.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

import streamlit as st

from components.review_panel import reason_label, render_review_panel
from utils import strings
from utils.api_client import ApiClient, ApiError, Unreachable, looks_like_national_id, shared_client
from utils.rtl import inject_rtl

inject_rtl()


def _case_body(res: dict, payload: dict, priority: str) -> dict:
    """What a case is registered from: the evaluated intake, under the person the evaluation found (if any)."""
    return {
        "per_id": res["person"]["per_id"] if res.get("person") else None,
        "employee_number": payload.get("employee_number"),
        "full_name": payload.get("full_name"),
        "national_id": payload.get("national_id"),
        "national_id_hash": payload.get("national_id_hash"),
        "subject": payload["subject"],
        "domain": payload["domain"],
        "priority": priority,
        "statutory_deadline": payload.get("statutory_deadline"),
        "reference_number": payload.get("reference_number"),
        "monetary_amount": payload.get("monetary_amount"),
        "document_id": payload.get("document_id"),
    }


def _draft_national_id_hash(document_id: int | None) -> str | None:
    """The hash of the national ID the loaded document's draft holds (the draft never carries the ID itself)."""
    draft = st.session_state.get("_loaded_intake_draft")
    if not document_id or not draft or st.session_state.get("_loaded_intake_doc_id") != document_id:
        return None
    return draft.get("national_id_hash")


def _render_intake_review(client: ApiClient, res: dict, payload: dict, priority: str) -> bool:
    """The review panel for a document that did not go the green path (or has no policy decision at all). Returns whether
    it was shown: the panel then replaces the manual commit form."""
    document_id = payload.get("document_id")
    draft = st.session_state.get("_loaded_intake_draft")
    if not document_id or not draft or st.session_state.get("_loaded_intake_doc_id") != document_id:
        return False
    policy = draft.get("policy")
    if policy and policy.get("path") == "auto_register":
        return False
    render_review_panel(
        client,
        key=f"review-doc-{document_id}",
        request={"document_id": document_id},
        policy=policy,
        targets=[{"case_id": c["case_id"], "subject": c["subject"]} for c in res.get("similar_cases", [])],
        intake=_case_body(res, payload, priority),
        document_id=document_id,
    )
    return True


def _render_status_change(client: ApiClient, case: dict, *, key: str, change: Callable[[str, str], dict], texts: dict) -> None:
    """A reason field and a button that change a case's status. The page then reruns, so the search below shows the new
    status at once. `texts` holds the label, placeholder, note, button, required, done and failed strings."""
    case_id = case["case_id"]
    st.divider()
    reason = st.text_input(texts["label"], key=f"{key}-reason-{case_id}", placeholder=texts["placeholder"])
    st.caption(texts["note"])
    if not st.button(texts["button"], key=f"{key}-{case_id}"):
        return
    if not reason.strip():
        st.warning(texts["required"])
        return
    try:
        changed = change(case_id, reason.strip())
    except (Unreachable, ApiError) as err:
        st.error(texts["failed"].format(reason=err))
        return
    events = client.get_case(case_id).get("events") or [{}]
    st.session_state["_status_notice"] = texts["done"].format(case_id=changed["case_id"], ev_id=events[-1].get("ev_id", "-"))
    st.rerun()


def _render_case_status_change(client: ApiClient, case: dict) -> None:
    """An open case can be closed with a reason; a closed one can be reopened with a reason."""
    if case["status"] == "CLS":
        _render_status_change(client, case, key="reopen", change=client.reopen_case, texts={
            "label": strings.REOPEN_REASON_LABEL, "placeholder": strings.REOPEN_REASON_PLACEHOLDER,
            "note": strings.REOPEN_NOTE, "button": strings.REOPEN_BUTTON, "required": strings.REOPEN_REASON_REQUIRED,
            "done": strings.REOPEN_DONE, "failed": strings.REOPEN_FAILED})
        return
    _render_status_change(client, case, key="close", change=client.close_case, texts={
        "label": strings.CLOSE_REASON_LABEL, "placeholder": strings.CLOSE_REASON_PLACEHOLDER,
        "note": strings.CLOSE_NOTE, "button": strings.CLOSE_BUTTON, "required": strings.CLOSE_REASON_REQUIRED,
        "done": strings.CLOSE_DONE, "failed": strings.CLOSE_FAILED})


def _queue_row(item: dict) -> dict:
    cols = strings.QUEUE_COLUMNS
    return {
        cols["document"]: f"#{item['document_id']} {item['filename']}",
        cols["subject"]: item.get("subject") or strings.QUEUE_NO_SUBJECT,
        cols["person"]: item.get("full_name") or "-",
        cols["domain"]: item["domain"],
        cols["confidence"]: f"{item['confidence']:.0%}" if item.get("confidence") is not None else "-",
        cols["reasons"]: "، ".join(reason_label(code) for code in item.get("reasons") or []),
        cols["action"]: strings.ACTION_LABELS.get(item["recommended_action"], item["recommended_action"]),
        cols["date"]: item["created_at"][:16].replace("T", " "),
    }


def _render_review_queue(client: ApiClient) -> None:
    """Every document the policy gate sent to a person and no person has acted on, whoever uploaded it. Picking one opens
    its review panel; an approval writes a human event with the document's id, and that takes it out of the queue."""
    st.subheader(strings.QUEUE_TITLE)
    st.caption(strings.QUEUE_CAPTION)
    for result_key in [k for k in st.session_state if k.startswith("queue-doc-") and k.endswith(":result")]:
        st.success(strings.QUEUE_HANDLED.format(document_id=result_key.split(":")[0].removeprefix("queue-doc-"),
                                                result=st.session_state[result_key]))
    try:
        queue = client.get_review_queue()
    except (Unreachable, ApiError) as err:
        st.error(strings.QUEUE_FAILED.format(reason=err))
        return
    if not queue:
        st.info(strings.QUEUE_EMPTY)
        return
    st.metric(strings.QUEUE_COUNT_LABEL, len(queue))
    st.dataframe([_queue_row(item) for item in queue], hide_index=True, width="stretch")

    by_id = {item["document_id"]: item for item in queue}
    document_id = st.selectbox(
        strings.QUEUE_PICK, list(by_id), key="queue_pick",
        format_func=lambda i: strings.QUEUE_ITEM.format(document_id=i, filename=by_id[i]["filename"],
                                                        subject=by_id[i].get("subject") or strings.QUEUE_NO_SUBJECT))
    try:
        draft = client.get_intake_draft(document_id)
    except (Unreachable, ApiError) as err:
        st.error(strings.QUEUE_DRAFT_FAILED.format(reason=err))
        return
    if draft is None:
        st.warning(strings.QUEUE_NO_DRAFT)
        return
    evaluation = draft.get("evaluation") or {}
    render_review_panel(
        client,
        key=f"queue-doc-{document_id}",
        request={"document_id": document_id},
        policy=draft.get("policy"),
        targets=[{"case_id": c["case_id"], "subject": c["subject"]} for c in evaluation.get("similar_cases", [])],
        intake=_case_body(evaluation, {**draft, "subject": draft.get("subject") or by_id[document_id]["filename"]},
                          evaluation.get("suggested_priority", "P2")),
        document_id=document_id,
    )


def _render_sla_alerts(client: ApiClient) -> None:
    st.subheader(strings.SLA_TITLE)
    st.caption(strings.SLA_CAPTION)
    max_days = st.slider(strings.SLA_MAX_DAYS, min_value=0, max_value=10, value=2, key="sla_max_days")
    try:
        alerts = client.get_sla_alerts(max_days)
    except (Unreachable, ApiError) as err:
        st.error(strings.SLA_ALERT_FAILED.format(reason=err))
        return
    if not alerts:
        st.info(strings.SLA_EMPTY)
        return
    for alert in alerts:
        days = alert.get("business_days_remaining")
        title = strings.SLA_ALERT_LINE.format(case_id=alert["case_id"], subject=alert["subject"],
                                              days=days if days is not None else strings.SLA_ALERT_NO_DEADLINE)
        with st.expander(title, expanded=alert.get("computed_priority") == "P1"):
            info = st.columns(4)
            info[0].metric(strings.SLA_PERSON, alert.get("person_name") or alert["per_id"])
            info[1].metric(strings.SLA_STATUS, strings.CASE_STATUS_LABELS.get(alert["status"], alert["status"]))
            info[2].metric(strings.SLA_DEADLINE, (alert.get("statutory_deadline") or "-")[:10])
            info[3].metric(strings.SLA_PRIORITY, alert["computed_priority"])
            if alert.get("computed_priority") == "P1":
                render_review_panel(client, key=f"review-case-{alert['case_id']}", request={"case_id": alert["case_id"]},
                                    case_id=alert["case_id"])
            else:
                st.caption(strings.SLA_NOT_P1)


def render_yahya_view(client: ApiClient) -> None:
    st.title(strings.YAHYA_TITLE)
    st.caption(strings.YAHYA_CAPTION)

    tab_intake, tab_queue, tab_sla, tab_search, tab_export = st.tabs(
        [strings.TAB_INTAKE, strings.TAB_QUEUE, strings.TAB_SLA, strings.TAB_SEARCH, strings.TAB_EXPORT])

    # ------------------------------------------------------------------ Tab 1: Intake & Evaluation
    with tab_intake:
        st.subheader("تقييم وفرز المعاملات الواردة")
        st.caption("التحقق الآلي من السوابق، كشف الازدواجية، وتحديد أولوية المعاملة بناءً على المهل النظامية.")

        # Document selection helper
        doc_options = {}
        try:
            docs = client.list_documents(page=1, page_size=50).get("items", [])
            for d in docs:
                doc_options[d["id"]] = f"مستند #{d['id']}: {d['filename']} ({d['status']})"
        except Exception:
            pass

        selected_doc_id = None
        if doc_options:
            use_doc = st.checkbox("ربط المعاملة بمستند مرفوع مسبقاً", value=False)
            if use_doc:
                selected_doc_id = st.selectbox(
                    "اختر المستند",
                    options=list(doc_options.keys()),
                    format_func=lambda x: doc_options[x],
                )
                if selected_doc_id is not None and st.session_state.get("_loaded_intake_doc_id") != selected_doc_id:
                    try:
                        draft = client.get_intake_draft(selected_doc_id)
                    except (Unreachable, ApiError) as err:
                        draft = None
                        st.warning(f"تعذّر جلب مسودة المستند: {err}")
                    st.session_state["_loaded_intake_doc_id"] = selected_doc_id
                    st.session_state["_loaded_intake_draft"] = draft
                    if draft:
                        st.session_state["intake_name"] = draft.get("full_name") or ""
                        st.session_state["intake_emp_no"] = draft.get("employee_number") or ""
                        st.session_state["intake_nid"] = ""     # the draft holds only a hash: nothing to show or fill in
                        if draft.get("domain") in ("PAY", "LEG", "AUD", "COR"):
                            st.session_state["intake_domain"] = draft["domain"]
                        st.session_state["intake_subj"] = draft.get("subject") or ""
                        st.session_state["intake_ref"] = draft.get("reference_number") or ""
                        st.session_state["intake_amount"] = float(draft.get("monetary_amount") or 0.0)
                        raw_deadline = draft.get("statutory_deadline")
                        parsed_deadline = None
                        if isinstance(raw_deadline, str) and raw_deadline.strip():
                            try:
                                parsed_deadline = datetime.fromisoformat(
                                    raw_deadline.strip().replace("Z", "+00:00")
                                ).date()
                            except ValueError:
                                parsed_deadline = None
                        st.session_state["intake_deadline"] = parsed_deadline
                loaded_draft = st.session_state.get("_loaded_intake_draft")
                if loaded_draft and loaded_draft.get("national_id_hash"):
                    st.caption(strings.INTAKE_NID_FROM_DOCUMENT)
                if loaded_draft:
                    conf = loaded_draft.get("confidence")
                    conf_text = f" (ثقة الاستخراج: {conf:.0%})" if isinstance(conf, (int, float)) else ""
                    st.info(
                        f"تمت تعبئة الحقول تلقائياً من مسودة المستند #{selected_doc_id}{conf_text}. "
                        "يرجى المراجعة والتعديل قبل التقييم والقيد."
                    )
            else:
                st.session_state.pop("_loaded_intake_doc_id", None)
                st.session_state.pop("_loaded_intake_draft", None)

        col1, col2 = st.columns(2)
        with col1:
            full_name = st.text_input("اسم الموظف / صاحب المعاملة *", key="intake_name")
            employee_number = st.text_input("الرقم الوظيفي (إن وجد)", key="intake_emp_no")
            national_id = st.text_input(
                "رقم الهوية الوطنية (للمطابقة المشفرة فقط)",
                key="intake_nid",
                help="يتم تشفيره فورياً ولا يظهر في رقم المعاملة أو الواجهة",
            )
            domain = st.selectbox(
                "نطاق المعاملة",
                options=["PAY", "LEG", "AUD", "COR"],
                format_func=lambda d: {
                    "PAY": "الرواتب والبدلات المالية (PAY)",
                    "LEG": "الشؤون القانونية والقضايا (LEG)",
                    "AUD": "المراجعة الداخلية والرقابة (AUD)",
                    "COR": "الاتصالات والمعاملات الإدارية (COR)",
                }.get(d, d),
                key="intake_domain",
            )

        with col2:
            subject = st.text_area("موضوع المعاملة / الدعوى *", key="intake_subj", height=105)
            reference_number = st.text_input("رقم المرجع / خطاب القيد / الدعوى", key="intake_ref")
            monetary_amount = st.number_input(
                "المبلغ المالي للمطالبة (ريال)",
                min_value=0.0,
                value=0.0,
                step=100.0,
                key="intake_amount",
            )
            deadline_date = st.date_input("الموعد النظامي النهائي (إن وجد)", value=None, key="intake_deadline")

        eval_button = st.button("تقييم المعاملة والتحقق من السوابق", type="primary")

        if eval_button:
            if not full_name.strip() or not subject.strip():
                st.error("يرجى إدخال اسم الموظف وموضوع المعاملة كحد أدنى.")
            else:
                deadline_iso = (
                    datetime.combine(deadline_date, datetime.min.time(), tzinfo=timezone.utc).isoformat()
                    if deadline_date
                    else None
                )
                payload = {
                    "full_name": full_name.strip(),
                    "employee_number": employee_number.strip() if employee_number else None,
                    "national_id": national_id.strip() if national_id else None,
                    "national_id_hash": _draft_national_id_hash(selected_doc_id) if not national_id.strip() else None,
                    "subject": subject.strip(),
                    "reference_number": reference_number.strip() if reference_number else None,
                    "monetary_amount": float(monetary_amount) if monetary_amount > 0 else None,
                    "domain": domain,
                    "statutory_deadline": deadline_iso,
                    "document_id": selected_doc_id,
                }
                try:
                    res = client.evaluate_intake(payload)
                    st.session_state["last_eval_result"] = res
                    st.session_state["last_eval_payload"] = payload
                except (Unreachable, ApiError) as err:
                    st.error(f"تعذّر تقييم المعاملة: {err}")

        # Display Evaluation Results & Case Commitment
        if "last_eval_result" in st.session_state:
            res = st.session_state["last_eval_result"]
            payload = st.session_state["last_eval_payload"]

            st.divider()
            st.subheader("نتيجة التقييم الآلي وقرار التوجيه")

            decision = res.get("decision")
            prio = res.get("suggested_priority", "P2")
            days_rem = res.get("business_days_remaining")

            if decision == "NO_MATCH":
                st.success(f"القرار: {strings.DECISION_LABELS.get(decision, decision)}")
            elif decision == "SIMILAR_FOUND":
                st.warning(f"القرار: {strings.DECISION_LABELS.get(decision, decision)}")
            else:
                st.info(f"القرار: {strings.DECISION_LABELS.get(decision, decision)}")

            # Priority & Deadlines
            cols = st.columns(3)
            with cols[0]:
                st.metric("الأولوية المقترحة", strings.PRIORITY_LABELS.get(prio, prio))
            with cols[1]:
                st.metric(
                    "أيام العمل المتبقية نظاماً",
                    f"{days_rem} يوم" if days_rem is not None else "غير محدد",
                )
            with cols[2]:
                st.metric(
                    "ملف الموظف المسجل",
                    res["person"]["per_id"] if res.get("person") else "جديد (سيتم إنشاء ملف PER)",
                )

            st.write(f"**سبب التوجيه**: {res.get('reason', '')}")

            # Show Similar Cases if any
            sim_cases = res.get("similar_cases", [])
            if sim_cases:
                st.markdown("#### المعاملات السابقة المطابقة:")
                for sc in sim_cases:
                    with st.expander(f"معاملة #{sc['case_id']} — {sc['subject']}"):
                        st.write(f"- **ملف الموظف**: `{sc['per_id']}`")
                        st.write(f"- **الحالة الحالية**: `{strings.CASE_STATUS_LABELS.get(sc['status'], sc['status'])}`")
                        st.write(f"- **الحقول المتطابقة**: {', '.join(sc['matched_fields'])}")
                        st.write(f"- **الفروقات**: {', '.join(sc['differences'])}")
                        if sc.get("last_event"):
                            st.write(f"- **آخر إجراء مسجل**: {sc['last_event']}")

            panel_shown = _render_intake_review(client, res, payload, prio)

            if not panel_shown:
                st.divider()
                # Commit Case Section (the manual form; the human-review panel replaces it when shown)
                st.subheader("اعتماد وقيد المعاملة")
                st.caption("تسجيل المعاملة رسمياً في سجلات الإدارة وإنشاء حدث القيد الأولي (EV-001).")

                commit_cols = st.columns(2)
                with commit_cols[0]:
                    final_prio = st.selectbox(
                        "الأولوية المعتمدة",
                        options=["P1", "P2", "P3"],
                        index=["P1", "P2", "P3"].index(prio) if prio in ["P1", "P2", "P3"] else 1,
                        key="commit_prio",
                    )
                with commit_cols[1]:
                    initial_notes = st.text_input(
                        "ملاحظة حدث القيد الأولي",
                        value="قيد المعاملة عبر نظام الاستقبال والفرز الآلي",
                        key="commit_notes",
                    )

                if st.button("اعتماد وقيد المعاملة رسمياً (Commit Case)", type="primary"):
                    create_body = {**_case_body(res, payload, final_prio), "initial_event_description": initial_notes.strip()}
                    try:
                        new_case = client.create_case(create_body)
                        st.success(
                            f"تم قيد المعاملة بنجاح برقم: {new_case['case_id']} تحت ملف الموظف: {new_case['per_id']}"
                        )
                        # Clear session state
                        del st.session_state["last_eval_result"]
                        del st.session_state["last_eval_payload"]
                    except (Unreachable, ApiError) as err:
                        st.error(f"تعذّر اعتماد المعاملة: {err}")

    # ------------------------------------------------------------------ Tab 2: human-review queue
    with tab_queue:
        _render_review_queue(client)

    # ------------------------------------------------------------------ Tab 3: SLA alerts
    with tab_sla:
        _render_sla_alerts(client)

    # ------------------------------------------------------------------ Tab 4: Hierarchy Search
    with tab_search:
        st.subheader("البحث الهرمي في ملفات الموظفين والمعاملات")
        st.caption("استعلام شامل عبر الاسم، الرقم الوظيفي، رقم المعاملة، أو رقم المرجع مع عرض التدرج الهرمي (PER ➔ CASE ➔ EV).")

        if notice := st.session_state.pop("_status_notice", None):
            st.success(notice)
        search_q = st.text_input("نص البحث", placeholder="أدخل اسم الموظف، الرقم الوظيفي، رقم المعاملة، أو رقم المرجع...")
        if looks_like_national_id(search_q):
            st.warning(strings.SEARCH_NATIONAL_ID_WARNING)
        elif search_q.strip():
            try:
                results = client.search_yahya(search_q.strip())
                if not results:
                    st.info("لم يتم العثور على أي نتائج مطابقة.")
                else:
                    st.write(f"تم العثور على {len(results)} ملف موظف مطابق:")
                    for p in results:
                        with st.container(border=True):
                            st.markdown(f"### ملف الموظف: {p['full_name']} (`{p['per_id']}`)")
                            col_p1, col_p2 = st.columns(2)
                            with col_p1:
                                st.write(f"**الرقم الوظيفي**: {p['employee_number'] or 'غير مسجل'}")
                            with col_p2:
                                st.write(f"**تاريخ القيد**: {p['created_at'][:10]}")

                            cases = p.get("cases", [])
                            st.markdown(f"**المعاملات المرتبطة ({len(cases)}):**")
                            for c in cases:
                                with st.expander(f"معاملة #{c['case_id']} — {c['subject']} [{strings.CASE_STATUS_LABELS.get(c['status'], c['status'])} | {c['priority']}]"):
                                    c_cols = st.columns(3)
                                    with c_cols[0]:
                                        st.write(f"- **النطاق**: {c['domain']}")
                                        st.write(f"- **الحالة**: {strings.CASE_STATUS_LABELS.get(c['status'], c['status'])}")
                                    with c_cols[1]:
                                        st.write(f"- **رقم المرجع**: {c.get('reference_number') or '-'}")
                                        st.write(f"- **الأولوية**: {c['priority']}")
                                    with c_cols[2]:
                                        amount_val = c.get('monetary_amount')
                                        st.write(f"- **المبلغ**: {amount_val:,.2f} ريال" if amount_val else "- **المبلغ**: -")
                                        st.write(f"- **الموعد**: {c['statutory_deadline'][:10] if c.get('statutory_deadline') else '-'}")

                                    # Events table
                                    events = c.get("events", [])
                                    if events:
                                        st.markdown("##### سجل الأحداث والتدقيق (Append-Only Events):")
                                        ev_data = [
                                            {
                                                "المعرف": e["ev_id"],
                                                "النوع": e["event_type"],
                                                "البيان": e["description"],
                                                "السابق": e.get("old_value") or "-",
                                                "الجديد": e.get("new_value") or "-",
                                                "السبب": e.get("reason") or "-",
                                                "التاريخ": e["created_at"][:16].replace("T", " "),
                                            }
                                            for e in events
                                        ]
                                        st.dataframe(ev_data, hide_index=True, width="stretch")
                                    _render_case_status_change(client, c)
            except (Unreachable, ApiError) as err:
                st.error(f"خطأ أثناء البحث: {err}")

    # ------------------------------------------------------------------ Tab 5: Sync & Audit Export
    with tab_export:
        st.subheader("تصدير سجل المزامنة والتدقيق الشامل")
        st.caption("تصدير السجل الكامل غير القابل للتعديل بصيغة Markdown أو JSON لأغراض التدقيق الرقابي والمزامنة الخارجية.")

        export_cols = st.columns(2)
        with export_cols[0]:
            if st.button("تجهيز تصدير Markdown"):
                try:
                    resp = client.export_yahya_sync(format="markdown")
                    st.download_button(
                        label="تنزيل تقرير Markdown",
                        data=resp.text,
                        file_name=f"ymg_system_audit_{datetime.now().strftime('%Y%m%d_%H%M')}.md",
                        mime="text/markdown",
                    )
                    st.success("تم تجهيز التقرير بنجاح.")
                except (Unreachable, ApiError) as err:
                    st.error(f"تعذّر التصدير: {err}")

        with export_cols[1]:
            if st.button("تجهيز تصدير JSON"):
                try:
                    resp = client.export_yahya_sync(format="json")
                    st.download_button(
                        label="تنزيل بيانات JSON",
                        data=resp.text,
                        file_name=f"ymg_system_sync_{datetime.now().strftime('%Y%m%d_%H%M')}.json",
                        mime="application/json",
                    )
                    st.success("تم تجهيز البيانات بنجاح.")
                except (Unreachable, ApiError) as err:
                    st.error(f"تعذّر التصدير: {err}")


render_yahya_view(shared_client())
