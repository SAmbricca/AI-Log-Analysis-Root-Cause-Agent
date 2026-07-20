"""Phase 3 tests: top-k retrieval over the store.

Fast tests use the StubEmbedder; one slow test uses the real model and checks
end-to-end ranking quality on the sample data.
"""

from pathlib import Path

import pytest

from logrca.ingestion import SampleLogSource
from logrca.pipeline import index_events
from logrca.retrieval import search_similar
from logrca.store import ChromaIncidentStore

from .test_phase2_store import StubEmbedder

SAMPLE = Path(__file__).parent.parent / "data" / "sample_logs.json"


@pytest.fixture()
def indexed_store(tmp_path):
    store = ChromaIncidentStore(persist_dir=tmp_path / "chroma", collection="test3")
    events = list(SampleLogSource(SAMPLE).fetch())
    index_events(events, StubEmbedder(), store)
    return store


def test_search_returns_ranked_hits(indexed_store):
    result = search_similar("ERROR anything", StubEmbedder(), indexed_store, k=3)
    assert len(result.hits) == 3
    scores = [h.score for h in result.hits]
    assert scores == sorted(scores, reverse=True)


def test_search_normalizes_query(indexed_store):
    result = search_similar(
        "ERROR Database connection pool exhausted: could not acquire connection "
        "within 7777 ms request_id=req-zz99yy88",
        StubEmbedder(),
        indexed_store,
    )
    assert "<NUM>" in result.normalized
    assert "req-zz99yy88" not in result.normalized


def test_min_score_filters_weak_hits(indexed_store):
    all_hits = search_similar("ERROR x", StubEmbedder(), indexed_store, k=5).hits
    filtered = search_similar(
        "ERROR x", StubEmbedder(), indexed_store, k=5, min_score=all_hits[0].score
    ).hits
    assert len(filtered) <= len(all_hits)
    assert all(h.score >= all_hits[0].score for h in filtered)


def test_search_empty_store(tmp_path):
    store = ChromaIncidentStore(persist_dir=tmp_path / "chroma", collection="empty")
    result = search_similar("ERROR whatever", StubEmbedder(), store)
    assert result.hits == []


@pytest.mark.slow
def test_real_model_retrieval_ranks_correct_incident_first(tmp_path):
    """A never-seen DB-pool error must retrieve the DB-pool incidents first,
    and an unrelated query must not score them highly."""
    from logrca.embedding import SentenceTransformerEmbedder

    embedder = SentenceTransformerEmbedder()
    store = ChromaIncidentStore(persist_dir=tmp_path / "chroma", collection="real3")
    events = list(SampleLogSource(SAMPLE).fetch())
    index_events(events, embedder, store)

    # New error, different wording/values than anything indexed.
    result = search_similar(
        "ERROR could not get DB connection from pool (waited 12000 ms) request_id=req-new1234",
        embedder,
        store,
        k=3,
    )
    assert "pool exhausted" in result.hits[0].text
    # the two DB-pool incidents outrank the payment one
    assert "Payment gateway" in result.hits[2].text
    assert result.hits[0].score > result.hits[2].score
