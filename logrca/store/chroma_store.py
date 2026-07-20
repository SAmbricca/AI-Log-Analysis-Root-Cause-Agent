"""Chroma-backed incident store (local, persistent, zero-ops).

Data lives in LOGRCA_CHROMA_DIR (default ./chroma_data). We pass embeddings in
explicitly — Chroma's built-in embedding function is disabled so the embedding
model stays under logrca/embedding/'s control.
"""

from __future__ import annotations

import os
from pathlib import Path

from ..ingestion.models import IncidentDoc
from .base import StoredIncident

DEFAULT_DIR = "./chroma_data"
DEFAULT_COLLECTION = "incidents"


class ChromaIncidentStore:
    def __init__(self, persist_dir: str | Path | None = None, collection: str | None = None):
        # Lazy import: chromadb is only needed when storage is actually used.
        import chromadb

        self.persist_dir = str(persist_dir or os.getenv("LOGRCA_CHROMA_DIR", DEFAULT_DIR))
        name = collection or os.getenv("LOGRCA_CHROMA_COLLECTION", DEFAULT_COLLECTION)
        self._client = chromadb.PersistentClient(path=self.persist_dir)
        # cosine distance: to_text() embeddings are normalized, so this is the
        # natural similarity metric.
        self._collection = self._client.get_or_create_collection(
            name=name, metadata={"hnsw:space": "cosine"}
        )

    def upsert(self, incidents: list[IncidentDoc], embeddings: list[list[float]]) -> None:
        if not incidents:
            return
        if len(incidents) != len(embeddings):
            raise ValueError(
                f"{len(incidents)} incidents but {len(embeddings)} embeddings"
            )
        # Stable incident ids make re-indexing the same window an update, not a dup.
        self._collection.upsert(
            ids=[inc.incident_id for inc in incidents],
            documents=[inc.to_text() for inc in incidents],
            metadatas=[inc.metadata() for inc in incidents],
            embeddings=embeddings,
        )

    def query(self, embedding: list[float], k: int = 5) -> list[StoredIncident]:
        n = self.count()
        if n == 0:
            return []
        res = self._collection.query(
            query_embeddings=[embedding],
            n_results=min(k, n),
            include=["documents", "metadatas", "distances"],
        )
        hits = []
        for i, incident_id in enumerate(res["ids"][0]):
            hits.append(
                StoredIncident(
                    incident_id=incident_id,
                    text=res["documents"][0][i],
                    metadata=res["metadatas"][0][i],
                    # cosine distance -> similarity
                    score=1.0 - res["distances"][0][i],
                )
            )
        return hits

    def count(self) -> int:
        return self._collection.count()
