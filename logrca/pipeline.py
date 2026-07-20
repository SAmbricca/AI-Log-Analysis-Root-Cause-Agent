"""High-level pipeline operations shared by the CLI and the MCP server.

Thin composition of the stage packages — no logic of its own beyond wiring.
"""

from __future__ import annotations

from .embedding import Embedder
from .ingestion import group_into_incidents
from .ingestion.models import IncidentDoc, LogEvent
from .rca.drafter import RcaDraft, RcaDrafter
from .retrieval import search_similar
from .store.base import IncidentStore


def draft_rca(
    error_text: str,
    embedder: Embedder,
    store: IncidentStore,
    drafter: RcaDrafter,
    k: int = 5,
    min_score: float = 0.0,
) -> RcaDraft:
    """Full online path: retrieve similar incidents, then draft the RCA."""
    result = search_similar(error_text, embedder, store, k=k, min_score=min_score)
    return drafter.draft(result)


def index_events(
    events: list[LogEvent],
    embedder: Embedder,
    store: IncidentStore,
) -> list[IncidentDoc]:
    """Group raw events into incidents, embed them, and upsert into the store.

    Returns the incidents that were indexed.
    """
    incidents = group_into_incidents(events)
    if incidents:
        embeddings = embedder.encode([inc.to_text() for inc in incidents])
        store.upsert(incidents, embeddings)
    return incidents
