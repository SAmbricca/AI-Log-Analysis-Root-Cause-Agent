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
from dataclasses import dataclass, field
from pathlib import Path

from .embedding import Embedder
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
