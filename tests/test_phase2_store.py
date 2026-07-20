"""Phase 2 tests: embedding wrapper, Chroma store round-trip, index pipeline.

Store/pipeline tests use a deterministic stub embedder so they're fast and
don't need the real model. One integration test loads the real
sentence-transformers model (slow on first run — it downloads ~80 MB).
"""

from pathlib import Path

import pytest

from logrca.ingestion import SampleLogSource, group_into_incidents
from logrca.pipeline import index_events
from logrca.store import ChromaIncidentStore

SAMPLE = Path(__file__).parent.parent / "data" / "sample_logs.json"


class StubEmbedder:
    """Deterministic tiny vectors: similar texts -> identical vectors."""

    dim = 8

    def encode(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            # crude bag-of-chars hash — deterministic and cheap
            vec = [0.0] * self.dim
            for i, ch in enumerate(text):
                vec[i % self.dim] += ord(ch) / 1000.0
            norm = sum(v * v for v in vec) ** 0.5 or 1.0
            out.append([v / norm for v in vec])
        return out


@pytest.fixture()
def store(tmp_path):
    return ChromaIncidentStore(persist_dir=tmp_path / "chroma", collection="test")


def _sample_incidents():
    events = list(SampleLogSource(SAMPLE).fetch())
    return group_into_incidents(events)


def test_upsert_and_count(store):
    incidents = _sample_incidents()
    embeddings = StubEmbedder().encode([i.to_text() for i in incidents])
    store.upsert(incidents, embeddings)
    assert store.count() == len(incidents) == 3


def test_upsert_is_idempotent(store):
    """Re-indexing the same window must update, not duplicate (stable ids)."""
    incidents = _sample_incidents()
    embeddings = StubEmbedder().encode([i.to_text() for i in incidents])
    store.upsert(incidents, embeddings)
    store.upsert(incidents, embeddings)
    assert store.count() == 3


def test_query_returns_most_similar_first(store):
    incidents = _sample_incidents()
    stub = StubEmbedder()
    embeddings = stub.encode([i.to_text() for i in incidents])
    store.upsert(incidents, embeddings)

    # Query with the exact embedding of incident 0 -> it must be the top hit.
    hits = store.query(embeddings[0], k=3)
    assert hits[0].incident_id == incidents[0].incident_id
    assert hits[0].score == pytest.approx(1.0, abs=1e-5)
    assert len(hits) == 3
    assert hits[0].score >= hits[1].score >= hits[2].score
    # metadata survived the round-trip
    assert hits[0].metadata["log_group"] == incidents[0].log_group


def test_query_empty_store(store):
    assert store.query([0.1] * StubEmbedder.dim, k=5) == []


def test_upsert_length_mismatch_raises(store):
    incidents = _sample_incidents()
    with pytest.raises(ValueError):
        store.upsert(incidents, [[0.0] * 8])


def test_index_events_pipeline(store):
    events = list(SampleLogSource(SAMPLE).fetch())
    incidents = index_events(events, StubEmbedder(), store)
    assert len(incidents) == 3
    assert store.count() == 3


@pytest.mark.slow
def test_real_model_embeds_and_ranks_sensibly(tmp_path):
    """Integration: real MiniLM model. Similar errors must beat unrelated ones."""
    from logrca.embedding import SentenceTransformerEmbedder

    embedder = SentenceTransformerEmbedder()
    store = ChromaIncidentStore(persist_dir=tmp_path / "chroma", collection="real")
    events = list(SampleLogSource(SAMPLE).fetch())
    index_events(events, embedder, store)

    query = "ERROR Database connection pool exhausted: could not acquire connection"
    [qvec] = embedder.encode([query])
    hits = store.query(qvec, k=3)

    # both DB-pool incidents should rank above the payment-gateway one
    top_two_sigs = {h.metadata["signature"] for h in hits[:2]}
    assert len(top_two_sigs) == 1  # same signature, two windows
    assert "pool exhausted" in hits[0].text
    assert "Payment gateway" in hits[2].text
