"""Closed cases as precedents: a dedicated ChromaDB collection (`closed_cases`), kept on disk next to the other data.

Only a case whose status is `CLS` is ever indexed, and a search is always bound to one domain, so a payroll precedent can
never be offered to a legal case. What is stored is the case id, the domain, the subject and a short resolution summary:
no person, no national ID (any that the text quotes is replaced before it is embedded or stored).
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

from services.privacy import redact_national_ids

log = logging.getLogger("feedback_loop.case_precedents")

COLLECTION = "closed_cases"
CLOSED = "CLS"
MAX_SUBJECT_CHARS = 300
MAX_RESOLUTION_CHARS = 600


@dataclass(frozen=True)
class Precedent:
    case_id: str
    domain: str
    subject: str
    resolution: str
    distance: float


def clip(text: str | None, limit: int) -> str:
    return " ".join(redact_national_ids(text).split())[:limit]


def digest(domain: str, subject: str, resolution: str) -> str:
    """What identifies the indexed content of a case: unchanged content is not embedded again."""
    return hashlib.sha256("\x1f".join((domain, subject, resolution)).encode("utf-8")).hexdigest()


class PrecedentStore:
    """`embedding_function` is Chroma's callable (a list of texts to a list of vectors); None means Chroma's default."""

    def __init__(self, path: Path, embedding_function=None):
        self._path = path
        self._embedding_function = embedding_function
        self._client = None
        self._collection = None

    def close(self) -> None:
        """Releases ChromaDB's open SQLite handle (required before replacing files on Windows during backup restore)."""
        client, self._client, self._collection = self._client, None, None
        if client is not None:
            system = getattr(client, "_system", None)
            if system is not None and callable(getattr(system, "stop", None)):
                try:
                    system.stop()
                except Exception:
                    pass
            try:
                from chromadb.api.client import SharedSystemClient
                SharedSystemClient.clear_system_cache()
            except Exception:
                pass

    @property
    def collection(self):
        if self._collection is None:    # lazy, like the corrections store: opening Chroma costs seconds
            import chromadb
            from chromadb.utils.embedding_functions import DefaultEmbeddingFunction

            self._path.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(path=str(self._path), settings=chromadb.Settings(anonymized_telemetry=False))
            self._collection = self._client.get_or_create_collection(
                COLLECTION, metadata={"hnsw:space": "cosine"},
                embedding_function=self._embedding_function or DefaultEmbeddingFunction(),
            )
        return self._collection

    def upsert(self, case_id: str, domain: str, subject: str, resolution: str) -> None:
        subject, resolution = clip(subject, MAX_SUBJECT_CHARS), clip(resolution, MAX_RESOLUTION_CHARS)
        self.collection.upsert(
            ids=[case_id],
            documents=[f"{subject}\n{resolution}".strip()],
            metadatas=[{"case_id": case_id, "domain": domain, "status": CLOSED, "subject": subject,
                        "resolution": resolution, "digest": digest(domain, subject, resolution)}],
        )

    def delete(self, case_ids: list[str]) -> None:
        if case_ids:
            self.collection.delete(ids=case_ids)

    def indexed(self) -> dict[str, str]:
        """case id -> digest of what is indexed for it."""
        reply = self.collection.get(include=["metadatas"])
        return {case_id: metadata.get("digest", "") for case_id, metadata in zip(reply["ids"], reply["metadatas"])}

    def count(self) -> int:
        return self.collection.count()

    def search(self, text: str, domain: str, limit: int, max_distance: float | None = None) -> list[Precedent]:
        """The `limit` closed cases of `domain` nearest to `text`, nearest first. The domain and the closed status are part
        of the query itself; they are checked again on what comes back."""
        total = self.count()
        query = clip(text, MAX_SUBJECT_CHARS + MAX_RESOLUTION_CHARS)
        if not query or not domain or limit <= 0 or total == 0:
            return []
        reply = self.collection.query(
            query_texts=[query],
            n_results=min(limit, total),
            where={"$and": [{"status": CLOSED}, {"domain": domain}]},
            include=["metadatas", "distances"],
        )
        found = []
        for case_id, metadata, distance in zip(reply["ids"][0], reply["metadatas"][0], reply["distances"][0]):
            if metadata.get("status") != CLOSED or metadata.get("domain") != domain:
                continue
            if max_distance is not None and distance > max_distance:
                continue
            found.append(Precedent(case_id, domain, metadata.get("subject", ""), metadata.get("resolution", ""), distance))
        return sorted(found, key=lambda p: p.distance)
