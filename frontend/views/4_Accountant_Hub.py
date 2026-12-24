"""Step 12 Phase C: Accountant Hub — Zero-LLM payroll cleaning & audit, local assistant + hardware probe,
local PIN/idle lock settings, and password-encrypted backup/restore."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from utils import strings
from utils.api_client import ApiError, shared_client

client = shared_client()
lock_token = st.session_state.get("lock_token")

st.title(strings.HUB_TITLE)
st.caption(strings.HUB_CAPTION)

tab_payroll, tab_assistant, tab_security = st.tabs([
    strings.HUB_TAB_PAYROLL,
    strings.HUB_TAB_ASSISTANT,
    strings.HUB_TAB_SECURITY,
])


def _completed_documents() -> list[dict]:
    try:
        items = client.list_documents(page=1, page_size=100).get("items", [])
    except ApiError:
        return []
    return [d for d in items if d.get("status") == "completed"]


docs = _completed_documents()
doc_labels = {d["id"]: f"#{d['id']} — {d['filename']}" for d in docs}

# ---------------------------------------------------------------------- Tab 1: Payroll cleaning & audit (Zero-LLM)
with tab_payroll:
    if not docs:
        st.info(strings.PAYROLL_EMPTY_DOCS)
    else:
        doc_ids = [d["id"] for d in docs]
        col_a, col_b = st.columns(2)
        with col_a:
            selected_id = st.selectbox(
                strings.PAYROLL_PICK_DOC,
                options=doc_ids,
                format_func=lambda i: doc_labels[i],
                key="hub_payroll_doc",
            )
        with col_b:
            compare_options = [None, *[i for i in doc_ids if i != selected_id]]
            compare_id = st.selectbox(
                strings.PAYROLL_PICK_COMPARE,
                options=compare_options,
                format_func=lambda i: strings.PAYROLL_NO_COMPARE if i is None else doc_labels[i],
                key="hub_payroll_compare",
            )

        if st.button(strings.PAYROLL_RUN_BUTTON, type="primary", icon=":material/cleaning_services:",
                     key="hub_payroll_run"):
            with st.spinner(strings.PAYROLL_RUNNING):
                try:
                    report = client.run_payroll_team(selected_id, compare_with_document_id=compare_id,
                                                     lock_token=lock_token)
                except ApiError as err:
                    st.error(strings.PAYROLL_FAILED.format(reason=err.detail))
                else:
                    st.session_state["hub_payroll_report"] = report
                    st.session_state.pop("hub_dl_bundle", None)
                    st.session_state.pop("hub_dl_clean", None)
                    st.session_state.pop("hub_dl_issues", None)

        report = st.session_state.get("hub_payroll_report")
        if report and report.get("document_id") == selected_id:
            audit = report["audit"]
            k1, k2, k3, k4 = st.columns(4)
            k1.metric(strings.PAYROLL_KPI_INPUT, audit["input_row_count"])
            k2.metric(strings.PAYROLL_KPI_CLEAN, audit["clean_row_count"])
            k3.metric(strings.PAYROLL_KPI_ISSUES, audit["issue_row_count"])
            k4.metric(strings.PAYROLL_KPI_QA, strings.PAYROLL_QA_PASS if report["qa_passed"] else strings.PAYROLL_QA_FAIL)

            with st.container(border=True):
                st.subheader(strings.PAYROLL_REPORT_HEADER)
                st.text(report["report_ar"])

            proposed = report.get("proposed_rules") or []
            if proposed:
                st.subheader(strings.PAYROLL_PROPOSED_HEADER)
                for idx, rule in enumerate(proposed):
                    with st.container(border=True):
                        c_info, c_btn = st.columns([3, 1])
                        c_info.write(f"`{rule['raw_column']}` → `{rule['suggested_field']}` — {rule['reason_ar']}")
                        if c_btn.button(strings.PAYROLL_APPROVE_RULE, key=f"approve_rule_{selected_id}_{idx}",
                                        width="stretch"):
                            try:
                                res = client.approve_payroll_rule(
                                    selected_id, rule["raw_column"], rule["suggested_field"], lock_token=lock_token
                                )
                            except ApiError as err:
                                st.error(strings.PAYROLL_FAILED.format(reason=err.detail))
                            else:
                                st.success(strings.PAYROLL_RULE_SAVED.format(message=res["message_ar"]))

            st.subheader(strings.PAYROLL_ISSUES_HEADER)
            issues = report.get("issues_preview") or []
            if issues:
                st.dataframe(pd.DataFrame(issues), width="stretch", hide_index=True)
            else:
                st.success(strings.PAYROLL_NO_ISSUES)

            clean_rows = report.get("clean_preview") or []
            if clean_rows:
                with st.expander(strings.PAYROLL_CLEAN_HEADER):
                    st.dataframe(pd.DataFrame(clean_rows), width="stretch", hide_index=True)

            if report.get("qa_passed"):
                st.subheader(strings.PAYROLL_DOWNLOAD_HEADER)
                d1, d2, d3 = st.columns(3)
                for col, part, label, state_key in (
                    (d1, "bundle_xlsx", strings.PAYROLL_DL_BUNDLE, "hub_dl_bundle"),
                    (d2, "clean_csv", strings.PAYROLL_DL_CLEAN, "hub_dl_clean"),
                    (d3, "issues_csv", strings.PAYROLL_DL_ISSUES, "hub_dl_issues"),
                ):
                    with col:
                        if st.button(label, key=f"prep_{part}_{selected_id}", width="stretch"):
                            try:
                                st.session_state[state_key] = client.export_payroll_part(
                                    selected_id, part, lock_token=lock_token  # type: ignore[arg-type]
                                )
                            except ApiError as err:
                                st.error(strings.PAYROLL_FAILED.format(reason=err.detail))
                        exp = st.session_state.get(state_key)
                        if exp is not None:
                            st.download_button(
                                strings.PAYROLL_DL_READY,
                                data=exp.content,
                                file_name=exp.filename,
                                mime=exp.media_type,
                                key=f"dl_{part}_{selected_id}",
                                width="stretch",
                            )

# ---------------------------------------------------------------------- Tab 2: Local Assistant & Hardware Probe
with tab_assistant:
    with st.container(border=True):
        h_title, h_btn = st.columns([4, 1])
        h_title.subheader(strings.HW_HEADER)
        if h_btn.button(strings.HW_REFRESH, icon=":material/memory:", key="hub_hw_refresh", width="stretch"):
            st.session_state.pop("hub_hw_status", None)
        if "hub_hw_status" not in st.session_state:
            try:
                st.session_state["hub_hw_status"] = client.get_hardware_status(lock_token=lock_token)
            except ApiError as err:
                st.error(strings.ERROR_GENERIC.format(status=err.status, reason=err.detail))
        hw = st.session_state.get("hub_hw_status")
        if hw:
            prof = hw["profile"]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric(strings.HW_TIER, hw["tier"])
            m2.metric(strings.HW_MODEL, hw.get("recommended_model") or strings.HW_NO_MODEL)
            m3.metric(strings.HW_RAM, f"{prof['ram_total_gb']:.1f} GB")
            m4.metric(strings.HW_DISK, f"{prof['disk_free_gb']:.1f} GB")
            st.caption(
                f"{strings.HW_GPU}: {prof.get('gpu_name') or strings.HW_NO_GPU} ({prof.get('gpu_vram_gb', 0):.1f} GB) — "
                f"{strings.HW_OLLAMA_ON if hw.get('ollama_reachable') else strings.HW_OLLAMA_OFF}"
            )
            st.write(hw.get("reason_ar", ""))
            for warn in hw.get("warnings_ar", []):
                st.warning(warn)

    st.subheader(strings.CHAT_HEADER)
    st.caption(strings.CHAT_CAPTION)
    chat_doc = st.selectbox(
        strings.PAYROLL_PICK_DOC,
        options=[None, *[d["id"] for d in docs]],
        format_func=lambda i: strings.PAYROLL_NO_COMPARE if i is None else doc_labels[i],
        key="hub_chat_doc",
    )
    use_llm = st.toggle(strings.CHAT_USE_LLM, value=False, key="hub_chat_use_llm")
    history = st.session_state.setdefault("hub_chat_history", [])
    for msg in history:
        with st.chat_message(msg["role"]):
            st.write(msg["content"])
            if msg.get("pending"):
                st.warning(strings.CHAT_APPROVAL_NOTE)

    prompt = st.chat_input(strings.CHAT_PLACEHOLDER, key="hub_chat_input")
    if prompt:
        history.append({"role": "user", "content": prompt})
        try:
            reply = client.payroll_chat(prompt, document_id=chat_doc, use_llm=use_llm, lock_token=lock_token)
        except ApiError as err:
            history.append({"role": "assistant", "content": strings.CHAT_FAILED.format(reason=err.detail)})
        else:
            history.append({
                "role": "assistant",
                "content": reply["reply_ar"],
                "pending": bool(reply.get("pending_approvals")),
            })
        st.rerun()

# ---------------------------------------------------------------------- Tab 3: Security, Lock & Encrypted Backup
with tab_security:
    st.subheader(strings.LOCK_SETUP_HEADER)
    try:
        lstat = client.get_lock_status(lock_token)
    except ApiError as err:
        lstat = {"configured": False}
        st.error(strings.ERROR_GENERIC.format(status=err.status, reason=err.detail))

    if lstat.get("configured"):
        st.success(strings.LOCK_STATUS_ACTIVE.format(minutes=lstat.get("idle_timeout_minutes", 15)))
    else:
        st.info(strings.LOCK_STATUS_INACTIVE)

    with st.form("hub_lock_setup_form"):
        cur_pw = st.text_input(strings.LOCK_CURRENT_PASSWORD, type="password", key="lock_cur_pw") \
            if lstat.get("configured") else None
        new_pw = st.text_input(strings.LOCK_NEW_PASSWORD, type="password", key="lock_new_pw")
        conf_pw = st.text_input(strings.LOCK_CONFIRM_PASSWORD, type="password", key="lock_conf_pw")
        idle_min = st.slider(strings.LOCK_IDLE_SLIDER, min_value=5, max_value=60,
                             value=int(lstat.get("idle_timeout_minutes", 15)), key="lock_idle_min")
        save_lock = st.form_submit_button(strings.LOCK_SAVE_BUTTON, type="primary")
    if save_lock:
        if len(new_pw) < 6:
            st.error(strings.LOCK_TOO_SHORT)
        elif new_pw != conf_pw:
            st.error(strings.LOCK_MISMATCH)
        else:
            try:
                res = client.setup_lock(new_pw, idle_timeout_minutes=idle_min, current_password=cur_pw)
            except ApiError as err:
                st.error(strings.LOCK_FAILED.format(reason=err.detail))
            else:
                st.session_state["lock_token"] = res["lock_token"]
                st.success(strings.LOCK_SAVED)
                st.rerun()

    if lstat.get("configured"):
        with st.form("hub_lock_disable_form"):
            dis_pw = st.text_input(strings.LOCK_CURRENT_PASSWORD, type="password", key="lock_disable_pw")
            dis_btn = st.form_submit_button(strings.LOCK_DISABLE_BUTTON)
        if dis_btn:
            try:
                client.disable_lock(dis_pw)
            except ApiError as err:
                st.error(strings.LOCK_FAILED.format(reason=err.detail))
            else:
                st.session_state.pop("lock_token", None)
                st.success(strings.LOCK_DISABLED)
                st.rerun()

    st.divider()
    st.subheader(strings.BACKUP_HEADER)
    st.caption(strings.BACKUP_CAPTION)
    st.warning(strings.BACKUP_KEY_NOTE)

    b_col1, b_col2 = st.columns(2)
    with b_col1:
        with st.container(border=True):
            st.write(f"**{strings.BACKUP_EXPORT_HEADER}**")
            with st.form("hub_backup_export_form"):
                bpw = st.text_input(strings.BACKUP_PASSWORD_LABEL, type="password", key="bk_pw")
                bpw2 = st.text_input(strings.BACKUP_PASSWORD_CONFIRM, type="password", key="bk_pw2")
                exp_btn = st.form_submit_button(strings.BACKUP_EXPORT_BUTTON, type="primary")
            if exp_btn:
                if len(bpw) < 8:
                    st.error(strings.BACKUP_PASSWORD_SHORT)
                elif bpw != bpw2:
                    st.error(strings.LOCK_MISMATCH)
                else:
                    try:
                        st.session_state["hub_backup_file"] = client.export_backup(bpw, lock_token=lock_token)
                    except ApiError as err:
                        st.error(strings.BACKUP_FAILED.format(reason=err.detail))
                    else:
                        st.success(strings.BACKUP_READY)
            bk_file = st.session_state.get("hub_backup_file")
            if bk_file is not None:
                st.download_button(
                    strings.BACKUP_DOWNLOAD_BUTTON,
                    data=bk_file.content,
                    file_name=bk_file.filename,
                    mime=bk_file.media_type,
                    key="hub_backup_download_btn",
                    width="stretch",
                )

    with b_col2:
        with st.container(border=True):
            st.write(f"**{strings.BACKUP_RESTORE_HEADER}**")
            st.caption(strings.BACKUP_RESTORE_WARNING)
            with st.form("hub_backup_restore_form"):
                up_file = st.file_uploader(strings.BACKUP_RESTORE_FILE, type=["hrabk"], key="bk_restore_file")
                rpw = st.text_input(strings.BACKUP_RESTORE_PASSWORD, type="password", key="bk_restore_pw")
                confirm_restore = st.checkbox(strings.BACKUP_RESTORE_CONFIRM, key="bk_restore_confirm")
                res_btn = st.form_submit_button(strings.BACKUP_RESTORE_BUTTON)
            if res_btn:
                if not confirm_restore:
                    st.warning(strings.BACKUP_RESTORE_NEED_CONFIRM)
                elif up_file is None:
                    st.warning(strings.BACKUP_RESTORE_FILE)
                else:
                    try:
                        summary = client.restore_backup(
                            up_file.name, up_file.getvalue(), rpw, lock_token=lock_token
                        )
                    except ApiError as err:
                        st.error(strings.BACKUP_RESTORE_FAILED.format(reason=err.detail))
                    else:
                        st.success(strings.BACKUP_RESTORE_DONE.format(
                            count=summary["restored_files"],
                            when=summary["created_at_utc"],
                        ))
