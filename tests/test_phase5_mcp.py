"""Phase 5 tests: MCP server tool wrappers.

Calls the FastMCP tools through the real MCP protocol layer
(call_tool -> schema validation -> our function), but in-process — no
subprocess, no network. The server's module-level embedder/store singletons
are swapped for stubs so tests stay fast and isolated.
"""

import asyncio
import json
from pathlib import Path

import pytest

import mcp_server.server as srv
from logrca.store import ChromaIncidentStore

from .test_phase2_store import StubEmbedder

SAMPLE = str(Path(__file__).parent.parent / "data" / "sample_logs.json")


@pytest.fixture()
def stub_backends(tmp_path, monkeypatch):
    """Point the server's singletons at a stub embedder + temp store."""
    store = ChromaIncidentStore(persist_dir=tmp_path / "chroma", collection="mcp5")
    monkeypatch.setattr(srv, "_embedder", StubEmbedder())
    monkeypatch.setattr(srv, "_store", store)
    return store


def call(tool: str, **arguments):
    """Invoke a tool through FastMCP's call_tool (validates input schema)."""
    result = asyncio.run(srv.mcp.call_tool(tool, {"params": arguments}))
    # Newer SDKs return (content_blocks, structured); older return just blocks.
    blocks = result[0] if isinstance(result, tuple) else result
    return blocks[0].text


def test_tools_are_registered():
    tools = asyncio.run(srv.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {
        "logrca_query_logs",
        "logrca_index_logs",
        "logrca_search_similar_incidents",
        "logrca_draft_rca",
    }
    # every tool carries a description for the client LLM
    assert all(t.description for t in tools)


def test_query_logs_groups_sample(stub_backends):
    out = json.loads(call("logrca_query_logs", sample_path=SAMPLE))
    assert out["events"] == 16
    assert len(out["incidents"]) == 3
    assert all("incident_id" in i and "sample_errors" in i for i in out["incidents"])


def test_query_logs_without_source_returns_actionable_error(stub_backends):
    out = call("logrca_query_logs")
    assert out.startswith("Error:")
    assert "sample_path" in out and "log_group" in out


def test_index_then_search_roundtrip(stub_backends):
    indexed = json.loads(call("logrca_index_logs", sample_path=SAMPLE))
    assert indexed["store_total"] == 3

    found = json.loads(call(
        "logrca_search_similar_incidents",
        error_text="ERROR Database connection pool exhausted",
        k=3,
    ))
    assert len(found["hits"]) == 3
    assert found["hits"][0]["score"] >= found["hits"][-1]["score"]
    assert found["hits"][0]["incident_id"]


def test_draft_rca_template_backend(stub_backends):
    call("logrca_index_logs", sample_path=SAMPLE)
    out = call("logrca_draft_rca",
               error_text="ERROR Database connection pool exhausted", k=3, min_score=0.0)
    assert out.startswith("backend: template")
    assert "1. Summary" in out


def test_draft_rca_claude_without_key_is_clean_error(stub_backends, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    out = call("logrca_draft_rca", error_text="ERROR anything", backend="claude")
    assert out.startswith("Error:")
    assert "ANTHROPIC_API_KEY" in out


def test_invalid_backend_rejected_by_schema(stub_backends):
    with pytest.raises(Exception):  # pydantic pattern validation
        call("logrca_draft_rca", error_text="ERROR x", backend="gpt")
