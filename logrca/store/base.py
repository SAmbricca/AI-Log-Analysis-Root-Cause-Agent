"""Storage interface — the swappable seam between the pipeline and any vector DB.

Pipeline code depends only on IncidentStore; ChromaIncidentStore is the MVP
implementation. A hosted vector DB later means one new class here, nothing else.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..ingestion.models import IncidentDoc


@dataclass
class StoredIncident:
    """A retrieval hit: the stored document text + metadata + similarity score."""

    incident_id: str
    text: str
    metadata: dict
    score: float  # cosine similarity in [0, 1]-ish (1 = identical)


class IncidentStore(Protocol):
    def upsert(self, incidents: list[IncidentDoc], embeddings: list[list[float]]) -> None: ...

    def query(self, embedding: list[float], k: int = 5) -> list[StoredIncident]: ...

    def count(self) -> int: ...
