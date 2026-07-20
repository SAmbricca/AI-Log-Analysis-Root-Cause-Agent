"""Phase 4 tests: RAG prompt assembly and RCA drafter backends.

Everything here is free/offline: prompt building, the template drafter, the
factory, the Claude drafter's guardrails (no key -> clear error), and the full
draft_rca pipeline with stubs. No real API calls.
"""

from pathlib import Path

import pytest

from logrca.ingestion import SampleLogSource
from logrca.pipeline import draft_rca, index_events
from logrca.rca import TemplateDrafter, build_rca_prompt, get_drafter
from logrca.rca.drafter import ClaudeDrafter
from logrca.retrieval import RetrievalResult, search_similar
from logrca.store import ChromaIncidentStore

from .test_phase2_store import StubEmbedder

SAMPLE = Path(__file__).parent.parent / "data" / "sample_logs.json"


@pytest.fixture()
def retrieval_result(tmp_path) -> RetrievalResult:
    store = ChromaIncidentStore(persist_dir=tmp_path / "chroma", collection="rca4")
    events = list(SampleLogSource(SAMPLE).fetch())
    index_events(events, StubEmbedder(), store)
    return search_similar("ERROR Database connection pool exhausted", StubEmbedder(), store, k=3)


# --- prompt ---

def test_prompt_contains_error_and_incidents(retrieval_result):
    prompt = build_rca_prompt(retrieval_result)
    assert "ERROR Database connection pool exhausted" in prompt
    for hit in retrieval_result.hits:
        assert hit.incident_id in prompt
    assert "similarity" in prompt
    assert "## Task" in prompt


def test_prompt_handles_no_hits():
    result = RetrievalResult(query="ERROR x", normalized="ERROR x", hits=[])
    prompt = build_rca_prompt(result)
    assert "none found" in prompt


# --- template drafter ---

def test_template_draft_has_all_sections(retrieval_result):
    draft = TemplateDrafter().draft(retrieval_result)
    assert draft.backend == "template"
    for section in ["1. Summary", "2. Likely root cause", "3. Evidence",
                    "4. Suggested next steps", "5. Confidence"]:
        assert section in draft.text
    # cites the top incident id and carries the prompt for transparency
    assert retrieval_result.hits[0].incident_id in draft.text
    assert draft.prompt == build_rca_prompt(retrieval_result)


def test_template_draft_no_history_is_low_confidence():
    result = RetrievalResult(query="ERROR y", normalized="ERROR y", hits=[])
    draft = TemplateDrafter().draft(result)
    assert "new failure mode" in draft.text
    assert "Low" in draft.text


def test_template_draft_is_deterministic(retrieval_result):
    a = TemplateDrafter().draft(retrieval_result)
    b = TemplateDrafter().draft(retrieval_result)
    assert a.text == b.text


# --- factory + claude guardrails ---

def test_factory_returns_template_by_default():
    assert isinstance(get_drafter(), TemplateDrafter)
    assert isinstance(get_drafter("template"), TemplateDrafter)


def test_factory_rejects_unknown_backend():
    with pytest.raises(ValueError):
        get_drafter("gpt")


def test_claude_drafter_requires_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        ClaudeDrafter()


# --- full pipeline ---

def test_draft_rca_end_to_end(tmp_path):
    store = ChromaIncidentStore(persist_dir=tmp_path / "chroma", collection="rca4e2e")
    events = list(SampleLogSource(SAMPLE).fetch())
    index_events(events, StubEmbedder(), store)
    draft = draft_rca(
        "ERROR Database connection pool exhausted",
        StubEmbedder(), store, TemplateDrafter(), k=3,
    )
    assert draft.backend == "template"
    assert "1. Summary" in draft.text
