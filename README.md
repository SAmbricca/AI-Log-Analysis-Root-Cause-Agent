# AI Log-Analysis & Root-Cause Agent

Ingests AWS CloudWatch logs, stores past incidents as embeddings in a local
vector DB, retrieves similar past incidents when a new error appears, and drafts
a root-cause summary with Claude. Exposes an MCP server so an agent can query
live CloudWatch data as a tool call.

See [CLAUDE.md](CLAUDE.md) for architecture and conventions, and
[BUILD_LOG.md](BUILD_LOG.md) for what's been built so far.

## Demo

![AI Log-Analysis agent: incident ingestion, semantic root-cause retrieval, and evaluation against a keyword baseline](docs/demo.gif)

Three acts: ingest CloudWatch logs into normalized incidents → diagnose a new
error written in plain English (two past incidents both say "connection pool
exhausted"; it picks the right one at 0.70 and ranks the near-duplicate second)
→ prove retrieval beats keyword search on a labeled benchmark.

Reproduce it yourself with [demo.ps1](demo.ps1):

```powershell
.\demo.ps1 -Warm     # once, off-camera: caches the embedding model + store
.\demo.ps1           # the walkthrough (use -Pause 4 to slow it down)
```

## Status

Phases 0–6 complete (core pipeline + retrieval evaluation harness). Cost policy: free-first — sample log data instead
of real AWS, local embeddings, and a mock RCA backend by default (real Claude is
opt-in via `ANTHROPIC_API_KEY`).

## Build phases explained

Each phase is explained here as it's completed (short factual entries also go
to [BUILD_LOG.md](BUILD_LOG.md)).

### Phase 0 — Scaffolding

**Goal:** a documented, installable skeleton before any pipeline code.

What exists after this phase: `CLAUDE.md` (architecture + conventions),
`BUILD_LOG.md` (running build log), `pyproject.toml` (project metadata and
dependencies: boto3, chromadb, sentence-transformers, anthropic, mcp),
`.env.example` (documents required env vars — never commit real secrets), and
the empty `logrca/` package with one subpackage per pipeline stage
(`ingestion/`, `embedding/`, `store/`, `retrieval/`, `rca/`) plus `mcp_server/`
and `tests/`.

Key convention set here: **all pipeline logic lives in `logrca/`**; the CLI and
the MCP server are thin wrappers importing it — one source of truth.

### Phase 1 — Ingestion

**Goal:** turn raw log events into normalized, incident-level documents — the
unit everything downstream (embedding, retrieval, RCA) operates on.

How it works, step by step:

1. **Fetch** ([logrca/ingestion/sources.py](logrca/ingestion/sources.py)):
   a `LogSource` yields `LogEvent`s. Two sources exist: `SampleLogSource`
   reads a committed JSON file (no AWS, no dependencies — the default for this
   practice project) and `CloudWatchLogSource` calls the real CloudWatch
   FilterLogEvents API via boto3, imported lazily so nothing breaks without AWS.
2. **Detect errors** ([logrca/ingestion/signatures.py](logrca/ingestion/signatures.py)):
   an event is an "error" if it has an ERROR/CRITICAL/FATAL level token, or —
   when there's no level — if it contains marker words (exception, timeout,
   refused, 5xx...). WARN alone is not an error.
3. **Normalize into signatures** (same file): volatile parts of the message
   (timestamps, UUIDs, hex ids, IPs, numbers, request-id values) are replaced
   with placeholders, so "same failure, different values" produces the *same*
   signature — that's the grouping key.
4. **Group into incidents** ([logrca/ingestion/grouping.py](logrca/ingestion/grouping.py)):
   errors are bucketed by `(log_group, signature)`; each bucket is split into
   separate incidents wherever there's a quiet gap of more than 5 minutes.
   Nearby non-error lines (±60 s, same-request-id lines ranked first) are
   attached as context, and request/trace ids are extracted.
5. **Normalize into `IncidentDoc`** ([logrca/ingestion/models.py](logrca/ingestion/models.py)):
   the final document with a stable id, time window, error + context events,
   and two renderers: `to_text()` (the deterministic text that will be
   embedded in Phase 2) and `metadata()` (flat fields for the vector store).

Try it:

```bash
python -m logrca ingest --sample data/sample_logs.json -v
```

On the committed sample (16 events) this yields exactly 3 incidents: a DB
connection-pool error at 12:00, the *same* error again at 14:15 (same
signature, separate incident because of the >5 min gap), and a payment-gateway
timeout. Verified by 8 pytest tests (`python -m pytest tests/`).

### Phase 2 — Embedding + storage

**Goal:** turn each `IncidentDoc` into a vector and persist it in a local
vector database, so similar past incidents can be found by meaning (not just
keywords) in Phase 3.

How it works, step by step:

1. **Embed** ([logrca/embedding/encoder.py](logrca/embedding/encoder.py)):
   `SentenceTransformerEmbedder` wraps a local sentence-transformers model
   (default `all-MiniLM-L6-v2` — small, CPU-friendly, ~80 MB, downloaded once;
   change it via `LOGRCA_EMBEDDING_MODEL`). It takes each incident's
   `to_text()` output and produces a normalized 384-dimension vector. Local
   model = no API calls, no cost. The model loads lazily so commands that
   don't embed stay fast.
2. **Store** ([logrca/store/chroma_store.py](logrca/store/chroma_store.py)):
   `ChromaIncidentStore` writes each incident (text + vector + flat metadata)
   into a persistent Chroma collection on disk (`./chroma_data`, gitignored).
   Cosine similarity is the distance metric. Two design points:
   - **Stable ids**: an incident's id is a hash of (log group, signature,
     start time), so re-indexing the same logs *updates* rather than
     duplicates — indexing is idempotent.
   - **Swappable interface** ([logrca/store/base.py](logrca/store/base.py)):
     pipeline code only knows the `IncidentStore` protocol (`upsert`, `query`,
     `count`), so Chroma could be replaced by a hosted vector DB by adding one
     class.
3. **Wire together** ([logrca/pipeline.py](logrca/pipeline.py)):
   `index_events(events, embedder, store)` = group → embed → upsert. The CLI
   and (later) the MCP server both call this one function — no duplicated
   pipeline logic.

Try it:

```bash
python -m logrca index --sample data/sample_logs.json
```

First run downloads the embedding model, then indexes the 3 sample incidents
into `./chroma_data`. Run it twice — the count stays 3 (idempotent). Verified
by 7 new pytest tests (fast ones use a stub embedder; one `slow`-marked
integration test uses the real model and asserts that a DB-pool query ranks
both DB-pool incidents above the payment-gateway one).

### Phase 3 — Retrieval

**Goal:** given a *new* error (text you paste, or later, one fetched live),
find the most similar past incidents — the raw material for the RCA draft in
Phase 4.

How it works, step by step
([logrca/retrieval/search.py](logrca/retrieval/search.py)):

1. **Normalize the query** with the *same* signature normalizer used at
   indexing time (Phase 1): timestamps, ids, and numbers in the new error
   become placeholders. This matters because stored incidents lead with their
   normalized signature — normalizing the query the same way lands it much
   closer in embedding space. The query is also prefixed `"Error signature: "`
   to mirror the stored documents' first line.
2. **Embed** the normalized query with the same local model (Phase 2).
3. **Query the store** for the top-k nearest incidents by cosine similarity,
   optionally dropping weak matches below `--min-score` so later phases don't
   feed irrelevant incidents to the LLM.
4. **Return a `RetrievalResult`** — original query, normalized form, and
   ranked hits, each with its similarity score, stored text, and metadata
   (including any known resolution).

Try it (after `index`):

```bash
python -m logrca search "ERROR could not get DB connection from pool (waited 12000 ms) request_id=req-new1234" -k 3
```

Note the wording differs from the indexed error ("could not get DB connection
from pool" vs "connection pool exhausted: could not acquire connection") — it
still ranks both DB-pool incidents first (score ≈ 0.65) with the unrelated
payment-gateway timeout far behind (≈ 0.37). That's semantic retrieval doing
its job. Verified by 5 new pytest tests.

### Phase 4 — RCA drafting

**Goal:** turn "here's a new error + similar past incidents" into an actual
root-cause analysis draft — the RAG step.

How it works, step by step:

1. **Assemble the RAG prompt**
   ([logrca/rca/prompt.py](logrca/rca/prompt.py)): `build_rca_prompt()` lays
   out the new error (raw + normalized signature), then each retrieved
   incident — id, similarity score, full stored text, and any known
   resolution — then the drafting instructions (5 fixed sections: Summary,
   Likely root cause, Evidence, Suggested next steps, Confidence). One prompt
   builder is shared by *all* backends, so they reason over identical context.
2. **Draft with a swappable backend**
   ([logrca/rca/drafter.py](logrca/rca/drafter.py)) — the cost-policy seam:
   - **`TemplateDrafter` (default, free, offline):** fills the 5 RCA sections
     deterministically from the retrieval evidence — top match becomes the
     likely root cause if similarity ≥ 0.6, known resolutions are surfaced,
     and confidence is stated honestly (it applies no causal reasoning, and
     says so). This proves the whole pipeline end-to-end at $0.
   - **`ClaudeDrafter` (opt-in, costs money):** sends the same prompt to the
     Anthropic API (`claude-sonnet-5` by default, `LOGRCA_RCA_MODEL` to
     change). Refuses to construct without `ANTHROPIC_API_KEY`, with a clear
     message — you can't spend money by accident.
3. **Full online path** ([logrca/pipeline.py](logrca/pipeline.py)):
   `draft_rca(error, embedder, store, drafter)` = retrieve (Phase 3) → draft.
   Every draft carries the exact prompt used (`--show-prompt` to inspect it).

Try it (after `index`):

```bash
python -m logrca rca "ERROR could not get DB connection from pool (waited 12000 ms)" -k 3
python -m logrca rca "..." --backend claude   # only if you set ANTHROPIC_API_KEY
```

The template backend correctly pins the new differently-worded error to the
stored DB-pool incidents (similarity 0.66) and emits an ordered
check-first-then-fix action list. Verified by 9 new pytest tests (prompt
assembly, all 5 sections present, determinism, no-history → low confidence,
missing-API-key guardrail, unknown-backend rejection, end-to-end).

### Phase 5 — MCP server

**Goal:** expose the pipeline as MCP tools so an agent (Claude Desktop, Claude
Code, or any MCP client) can query logs, search incidents, and draft RCAs as
tool calls — the "agent interface" of the project.

How it works, step by step
([mcp_server/server.py](mcp_server/server.py)):

1. **FastMCP server, thin wrappers only.** The server (`logrca_mcp`) imports
   the same `logrca` functions the CLI uses — `group_into_incidents`,
   `index_events`, `search_similar`, `draft_rca` — and contains no pipeline
   logic of its own (the "one source of truth" convention). Inputs are
   validated with Pydantic models, so the client LLM gets schemas with
   descriptions and constraints for free.
2. **Four tools:**
   - `logrca_query_logs` — fetch + group logs into incidents (read-only, no
     storage). Takes `sample_path` (local JSON, no AWS) *or* `log_group`
     (real CloudWatch).
   - `logrca_index_logs` — same fetch, then embed + upsert into the Chroma
     store (idempotent).
   - `logrca_search_similar_incidents` — semantic top-k search, returns
     ranked hits with scores as JSON.
   - `logrca_draft_rca` — the full online path; `backend` defaults to the
     free template, `claude` costs money and returns a clear error if
     `ANTHROPIC_API_KEY` is missing.
3. **Singletons for heavy state.** The embedding model (seconds to load) and
   the store are created once per server process, not per tool call.
4. **Errors are messages, not crashes.** Tool failures return actionable
   `"Error: ..."` strings (e.g. telling the agent to pass `sample_path` or
   `log_group`) so the client LLM can self-correct.

Run it standalone: `python -m mcp_server` (stdio transport). To use it from
Claude Code / Claude Desktop, register it in the MCP config, e.g.:

```json
{
  "mcpServers": {
    "logrca": {
      "command": "D:\\AI Log-Analysis\\.venv\\Scripts\\python.exe",
      "args": ["-m", "mcp_server"],
      "cwd": "D:\\AI Log-Analysis"
    }
  }
}
```

Then ask the agent things like *"index data/sample_logs.json, then draft an
RCA for: ERROR could not get DB connection from pool"*.

Verified two ways: 7 pytest tests calling the tools through the MCP protocol
layer in-process (schema validation included), plus a smoke test that launches
the real server as a stdio subprocess and drives it with an MCP client —
`list_tools` shows all 4 tools and `logrca_query_logs` returns the 3 expected
incidents.

### Phase 6 — Retrieval evaluation harness

**Goal:** measure retrieval quality with numbers instead of vibes, and guard
against regressions (e.g. when swapping the embedding model for a bigger one).

How it works, step by step:

1. **A labeled dataset** ([data/eval_logs.json](data/eval_logs.json) +
   [data/eval_queries.json](data/eval_queries.json)): a corpus of 12 distinct
   incident types (DB pool, payment timeout, OOM, disk full, expired TLS cert,
   NPE, Kafka rebalance, Redis pool, image-resizer OOM, upstream timeout, expired
   OAuth token, disk quota) and 18 queries. The set is deliberately *hard*: it
   mixes **near-duplicate** incidents that share vocabulary but have different
   root causes (DB pool vs Redis pool; two different OOMs) and **paraphrased**
   queries with almost no keyword overlap ("shoppers cannot complete purchases,
   the card processor never answers" vs "Payment gateway timeout"). Each query
   is labeled with a substring the relevant incident's signature must contain, so
   labels survive re-grouping/re-indexing, unlike hard-coded incident ids.
2. **Standard IR metrics** ([logrca/evaluation.py](logrca/evaluation.py)):
   `run_eval()` runs every query through the normal retrieval path and scores
   the ranking — **hit@1** (top hit is relevant), **hit@k** (any relevant hit
   in top k), **MRR** (mean reciprocal rank of the first relevant hit). A
   `misses()` helper lists the queries worth debugging.
3. **A keyword-search baseline** (`run_lexical_eval()`): the same queries scored
   by token-overlap (Jaccard) — roughly what grep-style log search gives you.
   Without a baseline, a bare "hit@1 = 1.00" proves nothing; the baseline is what
   makes the semantic result meaningful.
4. **A self-contained CLI** — `python -m logrca evaluate` indexes the eval
   corpus into a *throwaway* temp store (your real index stays clean), runs
   all queries, and prints a per-query scorecard. Add `--baseline` to print the
   keyword-vs-semantic delta; `--min-hit-rate 0.9` makes it exit non-zero when
   quality drops, so it can gate CI.

Try it:

```bash
python -m logrca evaluate --baseline
```

Current results with the default MiniLM model on the 18-query hardened set:

| Retrieval        | hit@1 | hit@5 | MRR  |
|------------------|-------|-------|------|
| Keyword baseline | 0.72  | 1.00  | 0.83 |
| **Semantic**     | **1.00** | **1.00** | **1.00** |

Semantic retrieval ranks every incident first (**+0.28 hit@1** over keyword
matching), and wins precisely on the paraphrased queries where lexical overlap
drops to zero. Two `slow` pytests lock this in: one enforces a quality floor
(hit@5 = 1.0, hit@1 ≥ 0.85), and one asserts semantic must *beat* the baseline —
so if the dataset ever becomes too easy (baseline ties), the test fails and tells
you the benchmark went stale.

Bonus: building the eval corpus immediately caught a real normalization bug —
`img_2231.png` didn't normalize (regex word-boundary issue), so identical
disk-full errors got different signatures and split into two incidents. That's
exactly the failure mode an eval harness exists to surface.

## Setup

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -e ".[dev]"

cp .env.example .env   # then fill in ANTHROPIC_API_KEY, AWS creds, etc.
```

## Layout

```
logrca/       shared pipeline package (single source of truth)
  ingestion/  CloudWatch fetch + incident grouping
  embedding/  local sentence-transformers wrapper
  store/      Chroma persistence
  retrieval/  top-k similarity search
  rca/        RAG prompt + Claude call
mcp_server/   thin MCP tool wrappers over logrca/
tests/
```
