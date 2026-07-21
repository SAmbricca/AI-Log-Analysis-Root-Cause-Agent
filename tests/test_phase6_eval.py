"""Phase 6 tests: retrieval evaluation harness.

Metric math is tested with hand-built results (no model); the real-model test
runs the actual eval dataset and enforces a quality floor — this is the
regression guard for swapping embedding models later.
"""

from pathlib import Path

import pytest

from logrca.evaluation import (
    EvalQuery,
    EvalReport,
    QueryResult,
    load_eval_queries,
    run_eval,
    run_lexical_eval,
)
from logrca.ingestion import SampleLogSource
from logrca.pipeline import index_events
from logrca.store import ChromaIncidentStore

DATA = Path(__file__).parent.parent / "data"


def _qr(rank, query="q", expected="x"):
    return QueryResult(
        query=EvalQuery(query=query, relevant_signature_contains=expected),
        first_relevant_rank=rank,
        top_signature="sig",
        top_score=0.5,
    )


# --- metric math ---

def test_metrics_perfect():
    report = EvalReport(k=5, results=[_qr(1), _qr(1), _qr(1)])
    assert report.hit_at_1 == 1.0
    assert report.hit_at_k == 1.0
    assert report.mrr == 1.0
    assert report.misses() == []


def test_metrics_mixed():
    # ranks: 1, 2, miss  ->  hit@1 = 1/3, hit@k = 2/3, MRR = (1 + 0.5 + 0)/3
    report = EvalReport(k=5, results=[_qr(1), _qr(2), _qr(None)])
    assert report.hit_at_1 == pytest.approx(1 / 3)
    assert report.hit_at_k == pytest.approx(2 / 3)
    assert report.mrr == pytest.approx((1.0 + 0.5) / 3)
    assert len(report.misses()) == 2


def test_metrics_empty():
    report = EvalReport(k=5)
    assert report.hit_at_1 == 0.0 and report.hit_at_k == 0.0 and report.mrr == 0.0


def test_relevance_match_is_case_insensitive():
    eq = EvalQuery(query="q", relevant_signature_contains="Pool Exhausted")
    assert eq.is_relevant("ERROR Database connection POOL EXHAUSTED: ...")
    assert not eq.is_relevant("ERROR something else")


# --- dataset files ---

def test_eval_dataset_files_load():
    queries = load_eval_queries(DATA / "eval_queries.json")
    # Hardened set: keyword-overlap + paraphrase queries, not just easy ones.
    assert len(queries) >= 15
    events = list(SampleLogSource(DATA / "eval_logs.json").fetch())
    assert len(events) > 0


# --- end-to-end with the real model ---

@pytest.mark.slow
def test_real_model_eval_meets_quality_floor(tmp_path):
    """The regression guard: on the labeled dataset, retrieval must stay good.

    If a future embedding-model swap breaks retrieval, this fails.
    """
    from logrca.embedding import SentenceTransformerEmbedder

    embedder = SentenceTransformerEmbedder()
    store = ChromaIncidentStore(persist_dir=tmp_path / "chroma", collection="eval6")
    events = list(SampleLogSource(DATA / "eval_logs.json").fetch())
    incidents = index_events(events, embedder, store)
    assert len(incidents) >= 10  # distinct error types in the eval corpus

    queries = load_eval_queries(DATA / "eval_queries.json")
    report = run_eval(queries, embedder, store, k=5)

    assert report.hit_at_k == 1.0            # every query finds its incident in top 5
    assert report.hit_at_1 >= 0.85           # nearly all rank it #1
    assert report.mrr >= 0.9


@pytest.mark.slow
def test_semantic_beats_keyword_baseline(tmp_path):
    """The benchmark must be hard enough that semantic search actually wins.

    If this ever fails because the baseline ties, the dataset has gone stale
    (too easy) — not that the model got better. Guards against reporting a
    meaningless metric on a saturated set.
    """
    from logrca.embedding import SentenceTransformerEmbedder

    embedder = SentenceTransformerEmbedder()
    store = ChromaIncidentStore(persist_dir=tmp_path / "chroma", collection="eval6b")
    events = list(SampleLogSource(DATA / "eval_logs.json").fetch())
    incidents = index_events(events, embedder, store)
    queries = load_eval_queries(DATA / "eval_queries.json")

    semantic = run_eval(queries, embedder, store, k=5)
    baseline = run_lexical_eval(queries, incidents, k=5)

    assert semantic.hit_at_1 > baseline.hit_at_1
    assert semantic.mrr > baseline.mrr
