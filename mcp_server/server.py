"""logrca_mcp — MCP server exposing the logrca pipeline as tool calls.

Thin wrappers over the logrca package (one source of truth — no pipeline
logic here). Tools:

- logrca_query_logs            : fetch + group logs into incidents (CloudWatch
                                 or a local sample file; read-only)
- logrca_index_logs            : fetch + group + embed + store incidents
- logrca_search_similar_incidents : top-k retrieval from the vector store
- logrca_draft_rca             : retrieve + draft a root-cause summary

Run:  python -m mcp_server   (stdio transport)
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from mcp.server.fastmcp import FastMCP

from logrca.ingestion import SampleLogSource, group_into_incidents
from logrca.ingestion.models import IncidentDoc

mcp = FastMCP("logrca_mcp")

# Embedder/store are process-wide singletons: the embedding model takes seconds
# to load and must not be reloaded on every tool call.
_embedder = None
_store = None


def _get_embedder():
    global _embedder
    if _embedder is None:
        from logrca.embedding import SentenceTransformerEmbedder

        _embedder = SentenceTransformerEmbedder()
    return _embedder


def _get_store():
    global _store
    if _store is None:
        from logrca.store import ChromaIncidentStore

        _store = ChromaIncidentStore()
    return _store


def _parse_ts(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _fetch_events(sample_path: str, log_group: str, start: str, end: str, region: str):
    if sample_path:
        source = SampleLogSource(sample_path)
    else:
        from logrca.ingestion import CloudWatchLogSource  # lazy: needs boto3/AWS

        if not log_group:
            raise ValueError(
                "log_group is required when not using sample_path. "
                "Pass sample_path for local JSON files, or log_group for CloudWatch."
            )
        source = CloudWatchLogSource(region=region or None)
    return list(
        source.fetch(
            log_group=log_group,
            start=_parse_ts(start) if start else None,
            end=_parse_ts(end) if end else None,
        )
    )


def _incident_summary(inc: IncidentDoc) -> dict:
    return {
        "incident_id": inc.incident_id,
        "title": inc.title,
        "signature": inc.signature,
        "log_group": inc.log_group,
        "started_at": inc.started_at.isoformat(),
        "ended_at": inc.ended_at.isoformat(),
        "error_count": inc.error_count,
        "request_ids": inc.request_ids,
        "sample_errors": [ev.message for ev in inc.error_events[:3]],
    }


class FetchInput(BaseModel):
    """Where to read logs from: a local sample file OR CloudWatch."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    sample_path: str = Field(
        default="",
        description="Path to a local sample-logs JSON file (e.g. 'data/sample_logs.json'). "
                    "If set, AWS is not touched.",
    )
    log_group: str = Field(
        default="",
        description="CloudWatch log group name (e.g. '/aws/lambda/my-fn'). "
                    "Required when sample_path is not set; optional filter otherwise.",
    )
    start: str = Field(default="", description="ISO start time, e.g. '2026-07-01T00:00:00Z'")
    end: str = Field(default="", description="ISO end time")
    region: str = Field(default="", description="AWS region (CloudWatch mode only)")


class SearchInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    error_text: str = Field(..., min_length=3,
                            description="The new error text to find similar past incidents for")
    k: int = Field(default=5, ge=1, le=20, description="Max results")
    min_score: float = Field(default=0.0, ge=0.0, le=1.0,
                             description="Drop hits below this cosine similarity (1.0 = identical)")


class RcaInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    error_text: str = Field(..., min_length=3, description="The new error text to analyze")
    backend: str = Field(
        default="template",
        pattern="^(template|claude)$",
        description="'template' = free deterministic draft (default). "
                    "'claude' = LLM draft; requires ANTHROPIC_API_KEY and costs money.",
    )
    k: int = Field(default=5, ge=1, le=20, description="Max similar incidents to use")
    min_score: float = Field(default=0.3, ge=0.0, le=1.0,
                             description="Drop incidents below this similarity")


@mcp.tool(
    name="logrca_query_logs",
    annotations={
        "title": "Query logs and group into incidents",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
def logrca_query_logs(params: FetchInput) -> str:
    """Fetch log events (CloudWatch or a local sample file) and group them into
    incident-level documents WITHOUT storing anything.

    Returns JSON: {"events": int, "incidents": [{incident_id, title, signature,
    log_group, started_at, ended_at, error_count, request_ids, sample_errors}]}
    """
    try:
        events = _fetch_events(params.sample_path, params.log_group,
                               params.start, params.end, params.region)
        incidents = group_into_incidents(events)
        return json.dumps(
            {"events": len(events), "incidents": [_incident_summary(i) for i in incidents]},
            indent=2,
        )
    except Exception as exc:
        return f"Error: {exc}"


@mcp.tool(
    name="logrca_index_logs",
    annotations={
        "title": "Index logs into the incident store",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    },
)
def logrca_index_logs(params: FetchInput) -> str:
    """Fetch + group logs, embed each incident, and upsert into the local
    Chroma store. Idempotent: re-indexing the same logs updates rather than
    duplicates. Returns JSON with the indexed incidents and the store total.
    """
    try:
        from logrca.pipeline import index_events

        events = _fetch_events(params.sample_path, params.log_group,
                               params.start, params.end, params.region)
        incidents = index_events(events, _get_embedder(), _get_store())
        return json.dumps(
            {
                "events": len(events),
                "indexed": [_incident_summary(i) for i in incidents],
                "store_total": _get_store().count(),
            },
            indent=2,
        )
    except Exception as exc:
        return f"Error: {exc}"


@mcp.tool(
    name="logrca_search_similar_incidents",
    annotations={
        "title": "Search similar past incidents",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def logrca_search_similar_incidents(params: SearchInput) -> str:
    """Find past incidents most similar to a new error text (semantic search
    over the local incident store).

    Returns JSON: {"query", "normalized", "hits": [{incident_id, score,
    title, log_group, window, resolution, text}]} — hits ranked most similar
    first, score is cosine similarity (1.0 = identical).
    """
    try:
        from logrca.retrieval import search_similar

        result = search_similar(params.error_text, _get_embedder(), _get_store(),
                                k=params.k, min_score=params.min_score)
        return json.dumps(
            {
                "query": result.query,
                "normalized": result.normalized,
                "hits": [
                    {
                        "incident_id": h.incident_id,
                        "score": round(h.score, 3),
                        "title": h.metadata.get("title", ""),
                        "log_group": h.metadata.get("log_group", ""),
                        "window": f"{h.metadata.get('started_at')} -> {h.metadata.get('ended_at')}",
                        "resolution": h.metadata.get("resolution", ""),
                        "text": h.text,
                    }
                    for h in result.hits
                ],
            },
            indent=2,
        )
    except Exception as exc:
        return f"Error: {exc}"


@mcp.tool(
    name="logrca_draft_rca",
    annotations={
        "title": "Draft a root-cause analysis",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def logrca_draft_rca(params: RcaInput) -> str:
    """Retrieve similar past incidents for a new error and draft a 5-section
    root-cause analysis (Summary / Likely root cause / Evidence / Next steps /
    Confidence).

    backend='template' (default) is free and offline; backend='claude' calls
    the Anthropic API (needs ANTHROPIC_API_KEY, costs money) — if the key is
    missing an explanatory error is returned instead.

    Returns the RCA draft as markdown, prefixed with the backend used.
    """
    try:
        from logrca.pipeline import draft_rca
        from logrca.rca import get_drafter

        drafter = get_drafter(params.backend)
        draft = draft_rca(params.error_text, _get_embedder(), _get_store(),
                          drafter, k=params.k, min_score=params.min_score)
        return f"backend: {draft.backend}\n\n{draft.text}"
    except Exception as exc:
        return f"Error: {exc}"


if __name__ == "__main__":
    mcp.run()
