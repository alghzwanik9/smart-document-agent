import importlib
from pathlib import Path

import streamlit as st

from components.document_table import render_document_table
from components.upload_widget import render_upload
from utils import strings
importlib.reload(strings)
from utils.api_client import shared_client
from utils.rtl import inject_rtl

st.set_page_config(page_title=strings.APP_TITLE, layout="wide")
inject_rtl()


def _view_path(name: str) -> str:
    """Resolve view path whether run from root or frontend directory."""
    if Path(f"frontend/views/{name}").is_file():
        return f"frontend/views/{name}"
    return f"views/{name}"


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
])

if not shared_client().has_key:
    st.error(strings.ERROR_NO_KEY)
    st.stop()

navigation.run()
