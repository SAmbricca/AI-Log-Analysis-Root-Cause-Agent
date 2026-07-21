"""Retrieval evaluation harness. (Phase 6)

Measures how well retrieval finds the right past incident for a new error,
using a labeled dataset of (query, relevant-signature-substring) pairs.

Metrics (standard IR measures):
- hit@1  : fraction of queries whose top hit is relevant
- hit@k  : fraction of queries with any relevant hit in the top k
- MRR    : mean reciprocal rank of the first relevant hit (1.0 = always #1)

Labels match on a substring of the stored incident's signature rather than on
incident ids, so re-grouping or re-indexing doesn't invalidate the dataset.
Run via: python -m logrca evaluate
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .embedding import Embedder
from .ingestion.models import IncidentDoc
from .retrieval import search_similar
from .store.base import IncidentStore


@dataclass
class EvalQuery:
    query: str
    relevant_signature_contains: str

    def is_relevant(self, hit_signature: str) -> bool:
        return self.relevant_signature_contains.lower() in hit_signature.lower()


@dataclass
class QueryResult:
    query: EvalQuery
    first_relevant_rank: int | None  # 1-based; None = no relevant hit in top k
    top_signature: str
    top_score: float


@dataclass
class EvalReport:
    k: int
    results: list[QueryResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def hit_at_1(self) -> float:
        return self._frac(lambda r: r.first_relevant_rank == 1)

    @property
    def hit_at_k(self) -> float:
        return self._frac(lambda r: r.first_relevant_rank is not None)

    @property
    def mrr(self) -> float:
        if not self.results:
            return 0.0
        return sum(
            1.0 / r.first_relevant_rank if r.first_relevant_rank else 0.0
            for r in self.results
        ) / len(self.results)

    def _frac(self, pred) -> float:
        return sum(1 for r in self.results if pred(r)) / len(self.results) if self.results else 0.0

    def misses(self) -> list[QueryResult]:
        """Queries whose top hit was NOT relevant — the ones worth debugging."""
        return [r for r in self.results if r.first_relevant_rank != 1]


def load_eval_queries(path: str | Path) -> list[EvalQuery]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return [EvalQuery(**item) for item in raw]


def run_eval(
    queries: list[EvalQuery],
    embedder: Embedder,
    store: IncidentStore,
    k: int = 5,
) -> EvalReport:
    """Run every labeled query against the store and score the rankings."""
    report = EvalReport(k=k)
    for eq in queries:
        result = search_similar(eq.query, embedder, store, k=k)
        first_relevant = None
        for rank, hit in enumerate(result.hits, 1):
            if eq.is_relevant(hit.metadata.get("signature", "")):
                first_relevant = rank
                break
        top = result.hits[0] if result.hits else None
        report.results.append(
            QueryResult(
                query=eq,
                first_relevant_rank=first_relevant,
                top_signature=(top.metadata.get("signature", "") if top else ""),
                top_score=(top.score if top else 0.0),
            )
        )
    return report


# --- keyword-search baseline -------------------------------------------------
#
# Semantic scores mean nothing on their own: if plain keyword matching ties them,
# the benchmark is too easy to prove the embeddings are earning their keep. This
# baseline is the reference point — roughly what grep-style log search gives you.

_TOKEN_RE = re.compile(r"[a-z0-9]+")

_STOPWORDS = frozenset({
    "error", "the", "a", "an", "to", "in", "on", "of", "for", "with", "and",
    "is", "are", "was", "were", "from", "at", "by", "it", "not", "cannot",
    "could", "keep", "keeps", "when", "applying",
})


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(text.lower()) if len(t) > 2 and t not in _STOPWORDS}


def _jaccard(a: set[str], b: set[str]) -> float:
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def run_lexical_eval(
    queries: list[EvalQuery],
    incidents: list[IncidentDoc],
    k: int = 5,
) -> EvalReport:
    """Score a keyword-overlap baseline on the same labeled set as run_eval.

    Ranks incidents by Jaccard token overlap between query and incident text,
    so semantic results can be reported as a delta over keyword search rather
    than as a bare number.
    """
    corpus = [(inc.signature, _tokens(inc.to_text())) for inc in incidents]
    report = EvalReport(k=k)
    for eq in queries:
        qt = _tokens(eq.query)
        ranked = sorted(
            ((_jaccard(qt, ct), sig) for sig, ct in corpus), key=lambda x: -x[0]
        )[:k]
        first_relevant = next(
            (rank for rank, (_, sig) in enumerate(ranked, 1) if eq.is_relevant(sig)), None
        )
        top_score, top_sig = ranked[0] if ranked else (0.0, "")
        report.results.append(
            QueryResult(
                query=eq,
                first_relevant_rank=first_relevant,
                top_signature=top_sig,
                top_score=top_score,
            )
        )
    return report
