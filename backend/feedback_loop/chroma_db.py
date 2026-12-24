"""The vectors of the user's corrections, in a ChromaDB collection kept on disk next to the other data.

What is embedded is the value the system got wrong; the corrected value and the field travel as metadata. Only the
embedding function (a local ONNX model by default, downloaded once) ever sees the text: nothing is sent to a service.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from services.privacy import is_national_id_field, looks_like_national_id

log = logging.getLogger("feedback_loop.chroma_db")

COLLECTION = "corrections"


def _where(domain: str | None) -> dict:
    """Only verified corrections ever; and, when a domain is asked for, only those recorded under that domain."""
    if domain is None:
        return {"verified": True}
    return {"$and": [{"verified": True}, {"domain": domain}]}


@dataclass(frozen=True)
class Neighbour:
    vector_id: str
    field_name: str
    original_value: str
    corrected_value: str
    distance: float
    verified: bool = True
    domain: str | None = None


class CorrectionStore:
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
        if self._collection is None:    # lazy: importing and opening Chroma costs seconds the tests never need
            import chromadb
            from chromadb.utils.embedding_functions import DefaultEmbeddingFunction

            self._path.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(path=str(self._path), settings=chromadb.Settings(anonymized_telemetry=False))
            self._collection = self._client.get_or_create_collection(
                COLLECTION, metadata={"hnsw:space": "cosine"},
                embedding_function=self._embedding_function or DefaultEmbeddingFunction(),
            )
        return self._collection

    def upsert(
        self,
        vector_id: str,
        field_name: str,
        original_value: str,
        corrected_value: str,
        verified: bool = True,
        domain: str | None = None,
    ) -> None:
        if looks_like_national_id(original_value) or looks_like_national_id(corrected_value) \
                or is_national_id_field(field_name):
            raise ValueError("A national ID is never written to the vector store")     # never quote the value
        metadata: dict[str, str | bool] = {
            "field_name": field_name,
            "corrected_value": corrected_value,
            "verified": bool(verified),
        }
        if domain:
            metadata["domain"] = domain
        self.collection.upsert(
            ids=[vector_id],
            documents=[original_value],
            metadatas=[metadata],
        )

    def delete(self, vector_ids: list[str]) -> None:
        if vector_ids:
            self.collection.delete(ids=vector_ids)

    def backfill_domain(self, domain: str = "PAY") -> int:
        """One-off migration: corrections recorded before domains existed get `domain`, so the strict domain filter can
        offer them again. Idempotent; returns how many were updated."""
        reply = self.collection.get(include=["metadatas"])
        legacy = [(vector_id, metadata) for vector_id, metadata in zip(reply["ids"], reply["metadatas"])
                  if not metadata.get("domain")]
        if legacy:
            self.collection.update(ids=[vector_id for vector_id, _ in legacy],
                                   metadatas=[{**metadata, "domain": domain} for _, metadata in legacy])
        return len(legacy)

    def count(self) -> int:
        return self.collection.count()

    def everything(self, domain: str | None = None) -> list[Neighbour]:
        """Every verified correction (of `domain`, when given), at distance 0: the caller decides which ones apply."""
        reply = self.collection.get(where=_where(domain), include=["documents", "metadatas"])
        return [
            Neighbour(
                vector_id,
                metadata["field_name"],
                document,
                metadata["corrected_value"],
                0.0,
                verified=metadata.get("verified") is True,
                domain=metadata.get("domain"),
            )
            for vector_id, document, metadata in zip(reply["ids"], reply["documents"], reply["metadatas"])
        ]

    def nearest(self, texts: list[str], per_text: int, domain: str | None = None) -> list[Neighbour]:
        """For each text its `per_text` nearest verified corrections (of `domain`, when given: the filter is part of the
        query, so a correction of another domain never takes a place among the nearest). A correction found by several
        texts keeps its best distance."""
        total = self.count()
        if not texts or total == 0:
            return []
        reply = self.collection.query(
            query_texts=texts,
            n_results=min(per_text, total),
            where=_where(domain),
            include=["documents", "metadatas", "distances"],
        )
        best: dict[str, Neighbour] = {}
        for ids, documents, metadatas, distances in zip(reply["ids"], reply["documents"], reply["metadatas"],
                                                        reply["distances"]):
            for vector_id, document, metadata, distance in zip(ids, documents, metadatas, distances):
                found = Neighbour(
                    vector_id,
                    metadata["field_name"],
                    document,
                    metadata["corrected_value"],
                    distance,
                    verified=metadata.get("verified") is True,
                    domain=metadata.get("domain"),
                )
                if vector_id not in best or distance < best[vector_id].distance:
                    best[vector_id] = found
        return sorted(best.values(), key=lambda n: n.distance)
