import importlib
import os
from pathlib import Path

# Keep usage stats off even when Streamlit is launched directly outside Docker.
os.environ.setdefault("STREAMLIT_BROWSER_GATHER_USAGE_STATS", "false")

import streamlit as st

from components.document_table import render_document_table
from components.upload_widget import render_upload
from utils import strings
importlib.reload(strings)
from utils.api_client import ApiError, shared_client
from utils.rtl import inject_rtl

st.set_page_config(page_title=strings.APP_TITLE, layout="wide")
inject_rtl()


def _view_path(name: str) -> str:
    """Resolve view path whether run from root or frontend directory."""
    if Path(f"frontend/views/{name}").is_file():
        return f"frontend/views/{name}"
    return f"views/{name}"


def _enforce_local_lock() -> None:
    """Shows the local PIN/password lock screen when a local lock is configured and the session is locked or idle."""
    client = shared_client()
    token = st.session_state.get("lock_token")
    try:
        status = client.get_lock_status(token)
    except ApiError:
        return
    if not status.get("configured"):
        st.session_state.pop("lock_token", None)
        return
    if status.get("unlocked") and token:
        try:
            client.touch_lock(token)
        except ApiError:
            st.session_state.pop("lock_token", None)
        else:
            with st.sidebar:
                if st.button(strings.LOCK_NOW_BUTTON, icon=":material/lock:", key="sidebar_lock_now", width="stretch"):
                    try:
                        client.lock_session(token)
                    except ApiError:
                        pass
                    st.session_state.pop("lock_token", None)
                    st.rerun()
            return

    st.session_state.pop("lock_token", None)
    _, center, _ = st.columns([1, 2, 1])
    with center:
        with st.container(border=True):
            st.title(strings.LOCK_SCREEN_TITLE)
            st.caption(strings.LOCK_SCREEN_CAPTION)
            backoff = int(status.get("locked_until_seconds") or 0)
            if backoff > 0:
                st.warning(strings.LOCK_BACKOFF_NOTE.format(seconds=backoff))
            with st.form("local_unlock_form"):
                password = st.text_input(strings.LOCK_PASSWORD_LABEL, type="password", key="unlock_password_input")
                submitted = st.form_submit_button(strings.LOCK_UNLOCK_BUTTON, type="primary", width="stretch")
            if submitted:
                try:
                    result = client.unlock_session(password)
                except ApiError as err:
                    st.error(strings.LOCK_FAILED.format(reason=err.detail))
                else:
                    st.session_state["lock_token"] = result["lock_token"]
                    st.rerun()
    st.stop()


def home() -> None:
    st.title(strings.APP_TITLE)
    st.caption(strings.APP_CAPTION)
    render_upload(shared_client())
    render_document_table(shared_client(), details_path=_view_path("1_Document_Details.py"))


navigation = st.navigation([
    st.Page(home, title=strings.NAV_HOME, icon=":material/folder_open:", url_path="", default=True),
    st.Page(_view_path("1_Document_Details.py"), title=strings.NAV_DETAILS, icon=":material/table_view:",
            url_path="Document_Details"),
    st.Page(_view_path("2_Analytics.py"), title=strings.NAV_ANALYTICS, icon=":material/monitoring:",
            url_path="Analytics"),
    st.Page(_view_path("3_Yahya_Intake.py"), title=strings.YAHYA_TITLE, icon=":material/account_tree:",
            url_path="YMG"),
    st.Page(_view_path("4_Accountant_Hub.py"), title=strings.NAV_ACCOUNTANT, icon=":material/shield_lock:",
            url_path="Accountant_Hub"),
])

if not shared_client().has_key:
    st.error(strings.ERROR_NO_KEY)
    st.stop()

_enforce_local_lock()
navigation.run()
