"""logrca CLI — thin wrapper over the pipeline package.

Usage:
    python -m logrca ingest --sample data/sample_logs.json
    python -m logrca ingest --log-group /aws/lambda/my-fn --start 2026-07-01T00:00:00Z  (real AWS)
    python -m logrca index --sample data/sample_logs.json
    python -m logrca search "ERROR Database connection pool exhausted"
    python -m logrca rca "ERROR Database connection pool exhausted"
    python -m logrca rca "..." --backend claude   (needs ANTHROPIC_API_KEY; costs money)
    python -m logrca evaluate
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

from .ingestion import SampleLogSource, group_into_incidents


def _parse_ts(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# --- output formatting (ASCII only: Windows consoles garble fancy glyphs) ----

WIDTH = 74


def _header(title: str, subtitle: str) -> None:
    print("=" * WIDTH)
    print(f" {title} | {subtitle}")
    print("=" * WIDTH)


def _when(start: datetime, end: datetime) -> str:
    """'2026-07-01 12:00:03 -> 12:00:07 UTC, lasted 4s' (short end if same day)."""
    secs = max(0, int((end - start).total_seconds()))
    lasted = f"{secs}s" if secs < 120 else f"{secs // 60}min {secs % 60}s"
    end_fmt = "%H:%M:%S" if start.date() == end.date() else "%Y-%m-%d %H:%M:%S"
    return (f"{start.strftime('%Y-%m-%d %H:%M:%S')} -> "
            f"{end.strftime(end_fmt)} UTC, lasted {lasted}")


def _when_iso(start_iso: str, end_iso: str) -> str:
    return _when(datetime.fromisoformat(start_iso), datetime.fromisoformat(end_iso))


def _similarity(score: float) -> str:
    """'0.70 [#######...] strong match' - a bar plus a plain-words verdict."""
    filled = max(0, min(10, round(score * 10)))
    bar = "#" * filled + "." * (10 - filled)
    if score >= 0.6:
        label = "strong match"
    elif score >= 0.4:
        label = "possible match"
    else:
        label = "weak match"
    return f"{score:.2f} [{bar}] {label}"


def _fetch_events(args: argparse.Namespace) -> list | None:
    """Build the right LogSource from CLI args and fetch events (None on error)."""
    if args.sample:
        source = SampleLogSource(args.sample)
    else:
        # Lazy import: only touch boto3/AWS when actually asked to.
        from .ingestion import CloudWatchLogSource

        if not args.log_group:
            print("error: --log-group is required when not using --sample", file=sys.stderr)
            return None
        source = CloudWatchLogSource(region=args.region)

    return list(
        source.fetch(
            log_group=args.log_group or "",
            start=_parse_ts(args.start) if args.start else None,
            end=_parse_ts(args.end) if args.end else None,
        )
    )


def cmd_ingest(args: argparse.Namespace) -> int:
    events = _fetch_events(args)
    if events is None:
        return 2
    incidents = group_into_incidents(events)

    _header("INGEST", "group raw log lines into incidents (nothing is stored yet)")
    print(f" Read {len(events)} log events -> found {len(incidents)} distinct incidents\n")
    for n, inc in enumerate(incidents, 1):
        print(f" INCIDENT {n} of {len(incidents)}   (id {inc.incident_id})")
        print(f"   What happened : {inc.title}")
        print(f"   Where         : {inc.log_group}")
        print(f"   When          : {_when(inc.started_at, inc.ended_at)}")
        print(f"   Size          : {inc.error_count} error lines"
              f" + {len(inc.context_events)} context lines")
        if inc.request_ids:
            print(f"   Affected reqs : {', '.join(inc.request_ids[:5])}")
        if args.verbose:
            print("   Text that would be embedded:")
            for line in inc.to_text().splitlines():
                print(f"   | {line}")
        print()
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    # Heavy imports (torch, chromadb) stay out of the ingest-only path.
    from .embedding import SentenceTransformerEmbedder
    from .pipeline import index_events
    from .store import ChromaIncidentStore

    events = _fetch_events(args)
    if events is None:
        return 2

    embedder = SentenceTransformerEmbedder(model_name=args.model)
    store = ChromaIncidentStore(persist_dir=args.chroma_dir)
    incidents = index_events(events, embedder, store)

    _header("INDEX", "convert incidents to embeddings and save them in the vector store")
    print(f" Read {len(events)} log events -> {len(incidents)} incidents embedded and stored\n")
    for n, inc in enumerate(incidents, 1):
        print(f"  {n:>2}. {inc.title}   ({inc.log_group})")
    print(f"\n Store location : {store.persist_dir}")
    print(f" Store now holds: {store.count()} incidents"
          " (re-running updates them, never duplicates)")
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    from .embedding import SentenceTransformerEmbedder
    from .retrieval import search_similar
    from .store import ChromaIncidentStore

    embedder = SentenceTransformerEmbedder(model_name=args.model)
    store = ChromaIncidentStore(persist_dir=args.chroma_dir)
    result = search_similar(
        args.error, embedder, store, k=args.k, min_score=args.min_score
    )

    _header("SEARCH", "find past incidents that look like this new error")
    print(f" Your error   : {result.query}")
    print(f" Normalized to: {result.normalized}")
    if not result.hits:
        print(f"\n No similar incidents found (searched {store.count()} stored incidents).")
        print(" This may be a new failure mode never seen before.")
        return 0
    print(f"\n Top {len(result.hits)} of {store.count()} stored incidents,"
          " most similar first:\n")
    for rank, hit in enumerate(result.hits, 1):
        meta = hit.metadata
        print(f" #{rank}  similarity {_similarity(hit.score)}")
        print(f"     {meta['title']}")
        print(f"     where {meta['log_group']} | {meta['error_count']} errors"
              f" | {_when_iso(meta['started_at'], meta['ended_at'])}")
        if meta.get("resolution"):
            print(f"     how it was fixed before: {meta['resolution']}")
        if args.verbose:
            for line in hit.text.splitlines():
                print(f"     | {line}")
        print()
    return 0


def cmd_rca(args: argparse.Namespace) -> int:
    from .embedding import SentenceTransformerEmbedder
    from .pipeline import draft_rca
    from .rca import get_drafter
    from .store import ChromaIncidentStore

    embedder = SentenceTransformerEmbedder(model_name=args.model)
    store = ChromaIncidentStore(persist_dir=args.chroma_dir)
    try:
        drafter = get_drafter(args.backend)
    except RuntimeError as exc:  # claude backend without an API key
        print(f"error: {exc}", file=sys.stderr)
        return 2

    draft = draft_rca(
        args.error, embedder, store, drafter, k=args.k, min_score=args.min_score
    )
    if args.show_prompt:
        _header("RAG PROMPT", "the exact context sent to the drafting backend")
        print(draft.prompt)
        print("=" * WIDTH, "\n")
    _header("ROOT-CAUSE ANALYSIS (draft)",
            f"backend: {draft.backend}" +
            (" - free, no LLM" if draft.backend == "template" else ""))
    print()
    print(draft.text)
    return 0


def cmd_evaluate(args: argparse.Namespace) -> int:
    import tempfile

    from .embedding import SentenceTransformerEmbedder
    from .evaluation import load_eval_queries, run_eval, run_lexical_eval
    from .pipeline import index_events
    from .store import ChromaIncidentStore

    embedder = SentenceTransformerEmbedder(model_name=args.model)
    queries = load_eval_queries(args.queries)

    # Index the eval corpus into a throwaway store so the real index stays clean.
    # ignore_cleanup_errors: Chroma holds files open on Windows until exit
    with tempfile.TemporaryDirectory(prefix="logrca_eval_", ignore_cleanup_errors=True) as tmp:
        store = ChromaIncidentStore(persist_dir=tmp, collection="evaluation")
        events = list(SampleLogSource(args.sample).fetch())
        incidents = index_events(events, embedder, store)
        _header("EVALUATE", "score retrieval quality on a labeled benchmark")
        print(f" Test setup: {len(incidents)} known incidents in a scratch store,"
              f" {len(queries)} test questions.")
        print(f" Each question is a re-worded error; a result counts if the right"
              f" incident\n appears in the top {args.k}.\n")

        report = run_eval(queries, embedder, store, k=args.k)
        baseline = run_lexical_eval(queries, incidents, k=args.k) if args.baseline else None

    print(" SCORES (1.00 = perfect)")
    print(f"   hit@1 {report.hit_at_1:.2f}  -> the #1 result was correct"
          f" {report.hit_at_1:.0%} of the time")
    print(f"   hit@{report.k} {report.hit_at_k:.2f}  -> the right incident was in the"
          f" top {report.k} {report.hit_at_k:.0%} of the time")
    print(f"   MRR   {report.mrr:.2f}  -> average position of the right answer"
          " (1.00 = always first)\n")
    if baseline is not None:
        print(" VS KEYWORD SEARCH (what plain text-matching would score)")
        print(f"   keyword search  : hit@1 {baseline.hit_at_1:.2f}   MRR {baseline.mrr:.2f}")
        print(f"   this system     : hit@1 {report.hit_at_1:.2f}   MRR {report.mrr:.2f}")
        print(f"   improvement     : hit@1 {report.hit_at_1 - baseline.hit_at_1:+.2f}   "
              f"MRR {report.mrr - baseline.mrr:+.2f}\n")
    print(" PER-QUESTION RESULTS ([OK] = right incident ranked #1)")
    for r in report.results:
        mark = "OK  " if r.first_relevant_rank == 1 else (
            f"#{r.first_relevant_rank}  " if r.first_relevant_rank else "MISS")
        print(f"   [{mark}] {_similarity(r.top_score)}  {r.query.query[:52]}")
        if r.first_relevant_rank != 1:
            print(f"          expected an incident containing:"
                  f" {r.query.relevant_signature_contains!r}")
            print(f"          top result was: {r.top_signature[:60]!r}")
    # Non-zero exit if quality dropped below threshold — usable as a CI gate.
    return 0 if report.hit_at_k >= args.min_hit_rate else 1


def _add_fetch_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--sample", help="path to a sample logs JSON file (no AWS needed)")
    p.add_argument("--log-group", help="log group to fetch/filter")
    p.add_argument("--start", help="ISO start time, e.g. 2026-07-01T00:00:00Z")
    p.add_argument("--end", help="ISO end time")
    p.add_argument("--region", help="AWS region (CloudWatch mode)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="logrca")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="fetch + group logs into incidents (no storage)")
    _add_fetch_args(p_ingest)
    p_ingest.add_argument("-v", "--verbose", action="store_true",
                          help="print the text that would be embedded")
    p_ingest.set_defaults(func=cmd_ingest)

    p_index = sub.add_parser("index", help="fetch + group + embed + store incidents in Chroma")
    _add_fetch_args(p_index)
    p_index.add_argument("--model", help="sentence-transformers model name (default from env)")
    p_index.add_argument("--chroma-dir", help="Chroma persistence directory (default ./chroma_data)")
    p_index.set_defaults(func=cmd_index)

    p_search = sub.add_parser("search", help="find past incidents similar to an error text")
    p_search.add_argument("error", help="the new error text to search for")
    p_search.add_argument("-k", type=int, default=5, help="max results (default 5)")
    p_search.add_argument("--min-score", type=float, default=0.0,
                          help="drop hits below this cosine similarity (default 0.0)")
    p_search.add_argument("--model", help="sentence-transformers model name (default from env)")
    p_search.add_argument("--chroma-dir", help="Chroma persistence directory (default ./chroma_data)")
    p_search.add_argument("-v", "--verbose", action="store_true",
                          help="print each hit's full stored text")
    p_search.set_defaults(func=cmd_search)

    p_rca = sub.add_parser("rca", help="retrieve similar incidents and draft a root-cause summary")
    p_rca.add_argument("error", help="the new error text")
    p_rca.add_argument("--backend", choices=["template", "claude"], default="template",
                       help="RCA backend: free deterministic template (default) or Claude "
                            "(needs ANTHROPIC_API_KEY; costs money)")
    p_rca.add_argument("-k", type=int, default=5, help="max similar incidents to use (default 5)")
    p_rca.add_argument("--min-score", type=float, default=0.3,
                       help="drop incidents below this similarity (default 0.3)")
    p_rca.add_argument("--model", help="sentence-transformers model name (default from env)")
    p_rca.add_argument("--chroma-dir", help="Chroma persistence directory (default ./chroma_data)")
    p_rca.add_argument("--show-prompt", action="store_true",
                       help="also print the assembled RAG prompt")
    p_rca.set_defaults(func=cmd_rca)

    p_eval = sub.add_parser("evaluate", help="score retrieval quality on a labeled dataset")
    p_eval.add_argument("--sample", default="data/eval_logs.json",
                        help="eval corpus logs JSON (default data/eval_logs.json)")
    p_eval.add_argument("--queries", default="data/eval_queries.json",
                        help="labeled queries JSON (default data/eval_queries.json)")
    p_eval.add_argument("-k", type=int, default=5, help="retrieval depth to evaluate (default 5)")
    p_eval.add_argument("--baseline", action="store_true",
                        help="also score a keyword-overlap baseline and report the delta")
    p_eval.add_argument("--model", help="sentence-transformers model name (default from env)")
    p_eval.add_argument("--min-hit-rate", type=float, default=0.0,
                        help="exit non-zero if hit@k falls below this (CI gate, default 0.0)")
    p_eval.set_defaults(func=cmd_evaluate)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
