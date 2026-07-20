# Build Log — AI Log-Analysis & Root-Cause Agent

A running, factual record of what was built in each phase. One entry per phase.
Each entry: **what was built**, **tools/libraries used and why**, **files
touched**, **decisions made**. Kept short so the project can be explained later
without re-reading the code.

---

## Phase 0 — Scaffolding

**What was built:** Project documentation and an empty Python package skeleton.
No pipeline logic yet.

**Tools/libraries used and why:**
- Python 3.11+ / `pyproject.toml` (PEP 621) — standard project metadata and
  dependency declaration.
- Dependencies declared (not yet exercised): `boto3` (CloudWatch), `chromadb`
  (vector store), `sentence-transformers` (local embeddings), `anthropic`
  (RCA LLM), `mcp` (MCP server). Pinned loosely for now; will tighten as each
  phase actually uses them.

**Files touched:**
- `CLAUDE.md` — project overview, architecture diagram, tech stack, conventions.
- `BUILD_LOG.md` — this log.
- `pyproject.toml` — project metadata + dependencies.
- `.gitignore` — Python + local artifacts (`.venv/`, `__pycache__/`, Chroma data,
  `.env`).
- `.env.example` — documents required env vars without committing secrets.
- `logrca/` package skeleton — `ingestion/`, `embedding/`, `store/`,
  `retrieval/`, `rca/` subpackages (empty `__init__.py` each).
- `mcp_server/__init__.py` — placeholder for the MCP tool wrappers.
- `tests/` — placeholder for tests.

**Decisions made:**
- Confirmed stack: Python, local sentence-transformers embeddings, Chroma
  (local persistent), incident-level chunking, Claude for RCA drafting.
- MCP server + CLI are thin wrappers over a single shared `logrca/` package
  (one source of truth for pipeline logic).
- Event-driven triggering deferred until the core pipeline works end-to-end.

---

## Phase 1 — Ingestion

**What was built:** The full ingestion pipeline: log sources → error detection →
signature normalization → incident grouping → `IncidentDoc`. Runs entirely on
committed sample data with **zero third-party dependencies** (boto3 imported
lazily, only when real CloudWatch is requested). Verified: 8 pytest tests pass;
`python -m logrca ingest --sample data/sample_logs.json` groups 16 sample
events into the 3 expected incidents.

**Tools/libraries used and why:**
- stdlib only (`dataclasses`, `re`, `json`, `argparse`, `hashlib`) — keeps the
  free/sample path dependency-free per Option A (spend $0 until proven).
- `boto3` — used by `CloudWatchLogSource` but imported inside the constructor,
  so nothing breaks without AWS installed/configured.
- `pytest` — test runner (only package installed in the venv so far).

**Files touched:**
- `logrca/ingestion/models.py` — `LogEvent` (raw event, CloudWatch-shaped),
  `IncidentDoc` (retrieval unit) with `to_text()` (deterministic embed text)
  and `metadata()` (flat dict for Chroma); stable sha256-based incident ids.
- `logrca/ingestion/signatures.py` — error detection (level token or textual
  markers; WARN alone is not an error) + signature normalization (timestamps,
  uuids, hex, IPs, numbers, request-id values → placeholders).
- `logrca/ingestion/grouping.py` — bucket errors by (log_group, signature),
  split buckets into windows on >5 min gaps, attach nearby non-error context
  (same-request-id lines ranked first), extract request/trace ids.
- `logrca/ingestion/sources.py` — `LogSource` protocol; `SampleLogSource`
  (JSON file) and `CloudWatchLogSource` (boto3 FilterLogEvents, paginated).
- `logrca/cli.py` + `logrca/__main__.py` — `python -m logrca ingest` command.
- `data/sample_logs.json` — 16 realistic events: recurring DB-pool error in two
  time windows, payment-gateway timeouts, request/trace ids, noise lines.
- `tests/test_ingestion.py` — 8 tests: signature stability across differing
  ids/numbers, detection rules, request-id extraction, expected grouping of the
  sample file, gap splitting, deterministic embed text.
- `.gitignore` — un-ignored `data/` (sample logs are committed).

**Decisions made:**
- Incident = (log_group, normalized signature) bucket split on >5 min quiet
  gaps; context = non-error lines within ±60 s, same-request-id first.
- Signatures normalize request-id *values* explicitly (test caught that hex-only
  normalization missed non-hex ids like `req-zz88xx77`).
- Deferred: `index` (Phase 2), `search` (Phase 3), `rca` (Phase 4) CLI commands.

---

## Phase 2 — Embedding + storage

**What was built:** Embedding wrapper + persistent Chroma store + the
`python -m logrca index` command wiring ingest → embed → store. Verified:
15/15 tests pass (incl. a real-model integration test); CLI indexes the 3
sample incidents and re-running is idempotent (count stays 3).

**Tools/libraries used and why:**
- `sentence-transformers` (`all-MiniLM-L6-v2` default) — local embeddings,
  zero API cost; model configurable via `LOGRCA_EMBEDDING_MODEL`.
- `chromadb` (PersistentClient, cosine space) — local zero-ops vector store.
- Both imported lazily so `ingest` and tests without storage stay light.

**Files touched:**
- `logrca/embedding/encoder.py` — `Embedder` protocol + 
  `SentenceTransformerEmbedder` (lazy model load, normalized vectors).
- `logrca/store/base.py` — `IncidentStore` protocol + `StoredIncident` hit
  type (the swappable storage seam).
- `logrca/store/chroma_store.py` — `ChromaIncidentStore`: upsert with stable
  ids (idempotent re-indexing), cosine query returning similarity scores,
  count; embeddings passed in explicitly (Chroma's embedder disabled).
- `logrca/pipeline.py` — `index_events(events, embedder, store)`; single
  wiring point shared by CLI and future MCP server.
- `logrca/cli.py` — `index` subcommand; fetch args factored out.
- `tests/test_phase2_store.py` — 7 tests: round-trip, idempotency, ranking,
  empty store, length mismatch, pipeline, real-model ranking (`slow` marker).
- `pytest.ini` — registers the `slow` marker.

**Decisions made:**
- Embeddings are computed by our wrapper and passed to Chroma explicitly —
  keeps the embedding model swappable independently of the store.
- Query API lives on the store now (returns `StoredIncident` with cosine
  similarity); Phase 3 retrieval will be a thin layer over it.

---

## Phase 3 — Retrieval

**What was built:** `search_similar(error_text, embedder, store, k, min_score)`
— normalize the query with the Phase 1 signature normalizer, embed with the
Phase 2 model, query the store, return ranked `RetrievalResult`. Plus the
`python -m logrca search "<error>"` command. Verified: 20/20 tests pass; CLI
search with a differently-worded DB-pool error ranks both DB-pool incidents
first (≈0.65) vs the payment timeout (≈0.37).

**Tools/libraries used and why:** no new dependencies — thin composition of
existing pieces (that was the point of the store's query API in Phase 2).

**Files touched:**
- `logrca/retrieval/search.py` — `search_similar` + `RetrievalResult`
  (query, normalized form, ranked hits).
- `logrca/retrieval/__init__.py` — exports.
- `logrca/cli.py` — `search` subcommand (`-k`, `--min-score`, `-v`).
- `tests/test_phase3_retrieval.py` — 5 tests: ranking order, query
  normalization, min-score filter, empty store, real-model end-to-end.

**Decisions made:**
- Queries are signature-normalized and prefixed `"Error signature: "` to
  mirror the stored documents' leading line — measurably closer matches.
- `min_score` threshold lives in retrieval (not the store) so the RCA phase
  can tune it without touching storage.
- Fix: Chroma requires collection names ≥3 chars (test names `t3`/`r3` → 
  `test3`/`real3`).

---

## Phase 4 — RCA drafting

**What was built:** The RAG step: one shared prompt builder + two drafter
backends behind an `RcaDrafter` protocol — `TemplateDrafter` (free,
deterministic, default) and `ClaudeDrafter` (opt-in, needs
`ANTHROPIC_API_KEY`) — plus `draft_rca()` in the pipeline and the
`python -m logrca rca` command. Verified: 29/29 tests pass; CLI produces a
sensible 5-section RCA from the sample index at $0; claude backend without a
key exits with a clear error instead of failing mid-call.

**Tools/libraries used and why:**
- No new installs. `anthropic` SDK is imported lazily inside `ClaudeDrafter`
  only — the free path never touches it (per Option A cost policy).

**Files touched:**
- `logrca/rca/prompt.py` — `build_rca_prompt()` + system prompt + fixed
  5-section RCA instructions; shared by all backends.
- `logrca/rca/drafter.py` — `RcaDraft`, `RcaDrafter` protocol,
  `TemplateDrafter`, `ClaudeDrafter` (model from `LOGRCA_RCA_MODEL`, default
  claude-sonnet-5), `get_drafter()` factory.
- `logrca/pipeline.py` — `draft_rca()` = search_similar → drafter.draft.
- `logrca/cli.py` — `rca` subcommand (`--backend`, `--min-score` default 0.3,
  `--show-prompt`).
- `tests/test_phase4_rca.py` — 9 tests (all offline, no API calls).

**Decisions made:**
- The template backend states its limits explicitly in the draft ("no causal
  reasoning applied") and caps confidence at Medium — honest output over
  impressive-looking output.
- Similarity ≥ 0.6 = "probably same failure mode"; below = "weak matches
  only"; `rca` default `--min-score` 0.3 keeps junk out of the prompt.
- Every `RcaDraft` carries the exact prompt used, so switching template →
  claude later is directly comparable.

---

## Phase 5 — MCP server

**What was built:** `mcp_server/server.py` — a FastMCP stdio server
(`logrca_mcp`) exposing four tools as thin wrappers over `logrca`:
`logrca_query_logs`, `logrca_index_logs`, `logrca_search_similar_incidents`,
`logrca_draft_rca`. Verified: 36/36 tests pass (7 new, calling tools through
the MCP protocol layer), plus a stdio-subprocess smoke test with a real MCP
client (list_tools → 4 tools; query_logs on the sample file → 3 incidents).

**Tools/libraries used and why:**
- `mcp` (official Python SDK, FastMCP) — decorator-based tools, auto schema
  generation from Pydantic models, stdio transport for local agent use.
- `pydantic` (already a transitive dep) — input validation with described,
  constrained fields; the client LLM sees these in the tool schemas.

**Files touched:**
- `mcp_server/server.py` — the server: 4 tools, Pydantic input models,
  process-wide embedder/store singletons (model loads once, not per call),
  errors returned as actionable "Error: ..." strings.
- `mcp_server/__main__.py` — `python -m mcp_server` entry point.
- `mcp_server/__init__.py` — updated docstring.
- `tests/test_phase5_mcp.py` — 7 tests: registration, sample grouping,
  actionable errors, index→search roundtrip, template RCA, claude-without-key
  guardrail, schema rejection of bad backends.
- `README.md` — Phase 5 walkthrough incl. Claude Desktop/Code MCP config.

**Decisions made:**
- Added a 4th tool (`logrca_index_logs`) beyond the three planned so an agent
  can build the index itself — without it the server is read-only against an
  index only the CLI can create.
- `logrca_query_logs` accepts `sample_path` as the AWS-free path, keeping the
  whole MCP surface usable at $0.
- Singleton embedder/store per server process; tests monkeypatch them.
- Fix: newer `mcp` SDK returns `(content, structured)` tuples from
  `call_tool` — test helper unwraps both shapes.

---

## Phase 6 — Retrieval evaluation harness

**What was built:** A labeled eval dataset + IR metrics (hit@1, hit@k, MRR) +
`python -m logrca evaluate` (self-contained: throwaway temp store, per-query
scorecard, `--min-hit-rate` CI gate). Verified: 42/42 tests pass; eval scores
hit@1 = 1.00 / MRR = 1.00 on 7 paraphrased queries over 7 incident types.

**Tools/libraries used and why:** no new dependencies — stdlib + existing
pipeline. Metrics are standard IR measures so results are comparable if the
embedding model is swapped.

**Files touched:**
- `data/eval_logs.json` — 17-event corpus, 7 distinct incident types.
- `data/eval_queries.json` — 7 paraphrased queries labeled by
  signature-substring (robust to re-grouping, unlike incident ids).
- `logrca/evaluation.py` — `EvalQuery`, `run_eval`, `EvalReport`
  (hit@1 / hit@k / MRR / misses()).
- `logrca/cli.py` — `evaluate` subcommand.
- `tests/test_phase6_eval.py` — 6 tests: metric math, dataset loading,
  real-model quality floor (hit@5 = 1.0, hit@1 ≥ 0.85) as regression guard.
- `logrca/ingestion/signatures.py` — bug fix found *by* the eval corpus:
  digit runs inside words (`img_2231`) didn't normalize due to `\b`, splitting
  identical errors into separate incidents. Dropped the word-boundary.

**Decisions made:**
- Scope: of the four stretch ideas, only the eval harness was built (user
  choice). Not built: resolution capture, Slack output, event-driven
  triggering (still out of scope, conflicts with $0 policy).
- Eval runs against a temp store, never the real index;
  `ignore_cleanup_errors=True` because Chroma holds files open on Windows.

---
