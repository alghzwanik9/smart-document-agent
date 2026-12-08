import pytest

from core.security import UploadRejected, safe_filename, validate_upload
from tests import samples

MB = 1024 * 1024


def accepted(name, data):
    return validate_upload(name, data, MB)


@pytest.mark.parametrize("name,data,expected", [
    pytest.param("a.pdf", samples.pdf_bytes(), "PDF", id="pdf"),
    pytest.param("a.docx", samples.docx_bytes(), "DOCX", id="docx"),
    pytest.param("a.xlsx", samples.xlsx_bytes(), "XLSX", id="xlsx"),
    pytest.param("a.csv", samples.csv_bytes(), "CSV", id="csv"),
    pytest.param("UPPER.XLSX", samples.xlsx_bytes(), "XLSX", id="upper-case-extension"),
])
def test_each_supported_type_is_accepted(name, data, expected):
    assert accepted(name, data)[0] == expected


@pytest.mark.parametrize("name,data,status", [
    pytest.param("a.exe", b"MZ....", 415, id="unsupported-extension"),
    pytest.param("noextension", b"abc", 415, id="no-extension"),
    pytest.param("a.pdf", b"", 400, id="empty"),
    pytest.param("a.pdf", b"not a pdf at all", 400, id="pdf-signature-missing"),
    pytest.param("a.docx", samples.xlsx_bytes(), 400, id="docx-that-is-an-xlsx"),
    pytest.param("a.xlsx", samples.docx_bytes(), 400, id="xlsx-that-is-a-docx"),
    pytest.param("a.xlsx", b"plain text", 400, id="xlsx-not-a-zip"),
    pytest.param("a.csv", b"a,b\x00c", 400, id="csv-with-binary"),
    pytest.param("a.pdf", b"%PDF-" + b"0" * (MB + 1), 413, id="too-large"),
])
def test_a_bad_file_is_refused_with_the_right_status(name, data, status):
    with pytest.raises(UploadRejected) as refused:
        accepted(name, data)
    assert refused.value.status_code == status


def test_the_content_decides_not_only_the_name():
    with pytest.raises(UploadRejected):
        accepted("report.pdf", samples.docx_bytes())


@pytest.mark.parametrize("raw,expected", [
    ("../../etc/passwd", "passwd"),
    ("C:\\Users\\x\\salaries.xlsx", "salaries.xlsx"),
    ("bad\x00name\n.csv", "badname.csv"),
    ("", "document"),
    (None, "document"),
    ("a" * 400 + ".pdf", ("a" * 400 + ".pdf")[:255]),
])
def test_safe_filename(raw, expected):
    assert safe_filename(raw) == expected


# ---------------------------------------------------------------------- national IDs never reach the access log
import logging

from main import create_app
from services.privacy import LOG_REDACTED, redact_request_target

NID = "1098765432"


def log_like_uvicorn(target: str) -> str:
    """Logs one access line the way uvicorn does (client, method, full path, http version, status) and returns it."""
    lines: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    access = logging.getLogger("uvicorn.access")
    handler = Capture()
    access.addHandler(handler)
    try:
        access.warning('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", target, "1.1", 200)
    finally:
        access.removeHandler(handler)
    return lines[0]


@pytest.mark.parametrize("target", [
    f"/yahya/search?q={NID}",
    "/yahya/search?q=1+098+765+432",
    "/yahya/search?q=1%20098%20765%20432",
    "/yahya/search?q=%D9%A1%D9%A0%D9%A9%D9%A8%D9%A7%D9%A6%D9%A5%D9%A4%D9%A3%D9%A2",    # the same ID in Arabic-Indic digits
    f"/yahya/search?q=%D9%81%D9%87%D8%AF%20{NID}",
])
def test_the_access_log_hides_a_national_id_typed_into_a_query(target):
    create_app()
    line = log_like_uvicorn(target)
    assert LOG_REDACTED in line and NID not in line and line.isascii()


def test_a_request_without_an_id_is_logged_unchanged():
    create_app()
    line = log_like_uvicorn("/yahya/search?q=LEG-2026-418&limit=5")
    assert "LEG-2026-418&limit=5" in line and LOG_REDACTED not in line
    assert 'GET' in line and line.endswith("200")


def test_a_decoded_id_cannot_forge_a_log_line():
    assert "\n" not in redact_request_target(f"/yahya/search?q={NID}%0AINFO:%20forged")


def test_the_filter_is_installed_once():
    from services.privacy import RedactAccessLog, protect_access_log
    for _ in range(3):
        protect_access_log()
    assert sum(isinstance(f, RedactAccessLog) for f in logging.getLogger("uvicorn.access").filters) == 1
