"""Retrieval: given new error text, find the top-k most similar past incidents.

Thin layer over the store's query API: normalize the query the same way
indexed incidents were normalized (signature placeholders), embed it, query.
Normalizing matters — indexed documents lead with their normalized signature,
so a query whose volatile parts (ids, numbers) are also normalized lands
closer in embedding space.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..embedding import Embedder
from ..ingestion.signatures import signature_of
from ..store.base import IncidentStore, StoredIncident


@dataclass
class RetrievalResult:
    """What downstream consumers (CLI, RCA prompt, MCP tool) get back."""

    query: str            # original error text
    normalized: str       # signature-normalized form actually embedded
    hits: list[StoredIncident]


def search_similar(
    error_text: str,
    embedder: Embedder,
    store: IncidentStore,
    k: int = 5,
    min_score: float = 0.0,
) -> RetrievalResult:
    """Embed `error_text` and return the top-k most similar stored incidents.

    `min_score` (cosine similarity, 1.0 = identical) filters weak matches so
    the RCA prompt isn't polluted with irrelevant incidents.
    """
    normalized = signature_of(error_text)
    [embedding] = embedder.encode([f"Error signature: {normalized}"])
    hits = [h for h in store.query(embedding, k=k) if h.score >= min_score]
    return RetrievalResult(query=error_text, normalized=normalized, hits=hits)
