"""What the agent's tools work with: the same database, learning store and layout store as the backend. The tools reach
documents by their id only, so the model can never name a path on the disk."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from core.config import Settings, load_settings
from database.connection import Database
from database.models import Document
from document_processing import ProcessingError, parse_document
from document_processing.layout_store import LayoutStore
from document_processing.ocr import make_ocr
from document_processing.table_extractor import Table, find_tables
from feedback_loop.chroma_db import CorrectionStore
from feedback_loop.learning_agent import LearningAgent


class ToolInputError(ValueError):
    """A tool was called with something it cannot act on; the message goes back to the model as the tool's answer."""


@dataclass
class AgentContext:
    settings: Settings
    db: Database
    learning: LearningAgent
    layouts: LayoutStore
    ocr_page: object | None = None
    _tables: dict[int, list[Table]] = field(default_factory=dict, repr=False)

    @property
    def exports_dir(self) -> Path:
        return self.settings.storage_dir / "exports"

    def document(self, session, document_id: int) -> Document:
        document = session.get(Document, document_id)
        if document is None:
            raise ToolInputError(f"لا يوجد مستند بالرقم {document_id}")
        return document

    def stored_file(self, document: Document) -> Path:
        """The original file inside the storage folder; never anything outside it."""
        root = self.settings.storage_dir.resolve()
        path = (root / document.stored_path).resolve()
        if path.parent != root or not path.is_file():
            raise ToolInputError(f"الملف الأصلي للمستند {document.id} غير موجود")
        return path

    def tables(self, document: Document) -> list[Table]:
        """The tables of the stored file, read once per document and kept for the rest of the conversation."""
        if document.id not in self._tables:
            try:
                parsed = parse_document(self.stored_file(document), document.file_type, self.ocr_page)
            except ProcessingError as exc:
                raise ToolInputError(f"تعذرت قراءة المستند {document.id}: {exc}") from exc
            self._tables[document.id] = find_tables(parsed.text)
        return self._tables[document.id]

    def close(self) -> None:
        self.db.dispose()


def open_context(settings: Settings | None = None) -> AgentContext:
    settings = settings or load_settings()
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.db_url, settings.national_id_hash_key)
    db.create_tables()
    return AgentContext(
        settings=settings,
        db=db,
        learning=LearningAgent(CorrectionStore(settings.chroma_dir), settings),
        layouts=LayoutStore(db),
        ocr_page=make_ocr(settings.ocr_languages),
    )
