"""Reading uploaded documents into plain text. `parse_document` picks the parser by file type."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

class ProcessingError(Exception):
    """A failure whose message is safe to store in `documents.error_message` and show to the user."""


@dataclass(frozen=True)
class OcrResult:
    """One scanned page read: its text, and how sure the reader was (0.0..1.0, or None when nobody measured it)."""

    text: str
    confidence: float | None = None
    source: str = "tesseract"       # who produced the text: "tesseract" or "vlm"


# PNG bytes of one page -> its text. A plain string is still accepted (confidence then unknown).
OcrPage = Callable[[bytes], "str | OcrResult"]


def ocr_result(read: "str | OcrResult") -> OcrResult:
    return read if isinstance(read, OcrResult) else OcrResult(text=read)


@dataclass(frozen=True)
class ScannedPage:
    """One page that had no text layer and was read from its picture."""

    number: int
    text: str
    confidence: float | None = None
    source: str = "tesseract"

    @property
    def measured_confidence(self) -> float | None:
        """How sure Tesseract was, or None when nobody measured it or the vision model re-read the page (its text is
        not scored by Tesseract, so a Tesseract score would say nothing about it)."""
        return self.confidence if self.source == "tesseract" else None


@dataclass
class ParsedDocument:
    text: str
    pages: int = 0          # PDF pages, or sheets for Excel; 0 when the format has no such notion
    ocr_pages: int = 0      # scanned PDF pages that were read by OCR
    scanned_pages: list[ScannedPage] = field(default_factory=list)

    @property
    def ocr_confidence(self) -> float | None:
        """The lowest Tesseract confidence among the scanned pages; None for a document that has none measured
        (digital PDF, Excel, CSV, Word, or a reader that gives no confidence)."""
        measured = [p.measured_confidence for p in self.scanned_pages if p.measured_confidence is not None]
        return min(measured) if measured else None

    @property
    def vlm_reread(self) -> bool:
        """Whether the vision model re-read any page: its text has no score, so it is reviewed instead."""
        return any(p.source == "vlm" for p in self.scanned_pages)


def parse_document(path: Path, file_type: str, ocr_page: OcrPage | None = None) -> ParsedDocument:
    # Imported here so the heavy libraries load only when a document of that type arrives.
    if file_type == "PDF":
        from document_processing.pdf_parser import parse_pdf
        return parse_pdf(path, ocr_page)
    if file_type in ("XLSX", "CSV"):
        from document_processing.excel_parser import parse_excel
        return parse_excel(path, file_type)
    if file_type == "DOCX":
        from document_processing.word_parser import parse_word
        return parse_word(path)
    raise ProcessingError(f"Unsupported file type: {file_type}")
