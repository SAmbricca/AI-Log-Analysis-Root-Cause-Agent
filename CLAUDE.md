# AI Log-Analysis & Root-Cause Agent

## Overview

An agent that ingests AWS CloudWatch logs, stores past incidents as embeddings
in a vector database, retrieves similar past incidents when a new error appears,
and drafts a root-cause summary using an LLM. It also exposes an MCP server so an
agent (e.g. Claude Desktop / Claude Code) can query live CloudWatch data as a
tool call.

## Architecture

```
                        ┌─────────────────────────┐
                        │   AWS CloudWatch Logs    │
                        └────────────┬─────────────┘
                                     │ boto3 (FilterLogEvents / Logs Insights)
                                     ▼
                     ┌───────────────────────────────┐
                     │   logrca/ingestion/            │
                     │  - fetch log events            │
                     │  - group into incident windows │
                     │  - normalize -> IncidentDoc    │
                     └───────────────┬───────────────┘
                                     ▼
                     ┌───────────────────────────────┐
                     │   logrca/embedding/            │
                     │  sentence-transformers wrapper │
                     └───────────────┬───────────────┘
                                     ▼
                     ┌───────────────────────────────┐
                     │   logrca/store/ (Chroma)       │
                     │  persistent collection of      │
                     │  IncidentDoc + embedding + meta│
                     └───────────────┬───────────────┘
                                     ▼
                     ┌───────────────────────────────┐
                     │      logrca/retrieval/         │
                     │  embed query -> top-k similar  │
                     │  incidents from Chroma         │
                     └───────────────┬───────────────┘
                                     ▼
                     ┌───────────────────────────────┐
                     │      logrca/rca/               │
                     │  build RAG prompt from top-k   │
                     │  incidents + new error, call   │
                     │  Claude, return RCA draft      │
                     └───────────────┬───────────────┘
                                     │
                 ┌───────────────────┴────────────────────┐
                 ▼                                         ▼
     ┌─────────────────────┐               ┌──────────────────────────┐
     │  CLI (batch index / │               │   mcp_server/            │
     │  ad-hoc query)      │               │  tools:                  │
     └─────────────────────┘               │  - logrca_query_logs     │
                                            │  - logrca_index_logs     │
                                            │  - logrca_search_similar_incidents│
                                            │  - logrca_draft_rca      │
                                            └──────────────────────────┘
```

### Data flow (two modes)

1. **Offline indexing**: historical CloudWatch logs → ingestion/grouping →
   embedding → Chroma. Run via CLI as a batch job to build up incident history.
2. **Online query**: a new error (pasted, or fetched live via the MCP tool) →
   embed → retrieve top-k similar past incidents from Chroma → assemble RAG
   prompt → Claude drafts root-cause summary. Reachable via CLI or MCP tool call.

## Tech stack

| Concern            | Choice                              | Why |
|--------------------|-------------------------------------|-----|
| Language/runtime   | Python 3.11+                        | Native boto3, first-class SDKs for the whole stack |
| AWS access         | boto3 (CloudWatch Logs)             | Official AWS SDK for Python |
| Embeddings         | sentence-transformers (`all-MiniLM-L6-v2` default) | Local, no API cost, swappable for a larger model |
| Vector DB          | Chroma (persistent, local)          | Zero-ops for MVP, swappable behind a storage interface |
| RCA LLM            | Anthropic Claude (Sonnet)           | Drafts root-cause summaries from retrieved context |
| Agent interface    | MCP (official Python SDK)           | Exposes pipeline as tool calls to any MCP client |
| CLI                | argparse (`python -m logrca`)       | Stdlib, zero deps; batch indexing + ad-hoc queries |

## Project layout / conventions

```
logrca/                # shared importable package — single source of truth
  ingestion/           # CloudWatch fetch + incident grouping + normalization
  embedding/           # sentence-transformers wrapper
  store/               # Chroma persistence
  retrieval/           # top-k similarity search
  rca/                 # RAG prompt + Claude call
mcp_server/            # thin MCP tool wrappers over logrca/
cli/ (or logrca/cli)   # batch index + ad-hoc query entry points
tests/
```

Conventions:
- **One source of truth**: all ingestion/embedding/retrieval/RCA logic lives in
  `logrca/`. The MCP server and CLI are thin wrappers that import it — no
  duplicated pipeline logic.
- **Retrieval unit = incident-level documents**: raw log events are grouped (by
  time window + resource/request-id where available) into a normalized
  `IncidentDoc` before embedding, not embedded line-by-line.
- **Storage is swappable**: Chroma is accessed behind a thin interface so a
  hosted vector DB can replace it later without touching pipeline code.
- **Secrets via env**: AWS creds (standard boto3 chain) and `ANTHROPIC_API_KEY`
  come from the environment / `.env`, never committed.
- **Every phase is explained in README.md**: after completing a phase, add a
  "how it works, step by step" section to README.md's "Build phases explained"
  (user-facing walkthrough) in addition to the short factual BUILD_LOG.md entry.

## Build phases

See `BUILD_LOG.md` for what's actually been built. Planned order:
0. Scaffolding (docs + package skeleton)
1. Ingestion (CloudWatch fetch + incident grouping)
2. Embedding + storage (sentence-transformers + Chroma indexer)
3. Retrieval (top-k similarity search)
4. RCA drafting (RAG prompt + Claude)
5. MCP server (tool wrappers)
6. Stretch: event-driven triggering, output integrations, retrieval eval

## Status

Phases 0–6 complete: full pipeline (ingestion → embedding → storage →
retrieval → RCA drafting; free template backend by default, Claude opt-in),
reachable via the CLI and the MCP server (`python -m mcp_server`, stdio), plus
a retrieval evaluation harness (`python -m logrca evaluate`; hit@1 = 1.00 on
the labeled dataset). See BUILD_LOG.md. Not built (out of scope): resolution
capture, Slack/output integrations, event-driven triggering.
Cost policy (Option A): build everything free-first — sample log data instead of
real AWS, local embeddings, and a mock RCA backend by default with real Claude
as an opt-in via `ANTHROPIC_API_KEY`. Event-driven triggering (CloudWatch
Alarms → EventBridge) is explicitly out of scope until the core pipeline works
end-to-end.
