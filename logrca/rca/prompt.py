"""RAG prompt assembly for RCA drafting.

One prompt builder shared by every drafter backend, so the free template
drafter and the Claude drafter reason over exactly the same context.
"""

from __future__ import annotations

from ..retrieval import RetrievalResult

SYSTEM_PROMPT = """\
You are an SRE assistant drafting a root-cause analysis (RCA) for a new
production error, using similar past incidents retrieved from an incident
database. Be concrete and cautious: ground every claim in the retrieved
incidents or the new error itself, cite incidents by their id, and clearly
mark speculation. If the retrieved incidents are not actually similar, say so
instead of forcing a match."""

RCA_INSTRUCTIONS = """\
Draft an RCA with exactly these sections:
1. Summary — one or two sentences on what is happening.
2. Likely root cause — the most probable cause given past incidents; cite ids.
3. Evidence — which past incidents support this and how similar they are.
4. Suggested next steps — ordered, concrete actions (checks first, then fixes).
5. Confidence — high/medium/low, with one sentence why."""


def build_rca_prompt(result: RetrievalResult) -> str:
    """Assemble the user-turn prompt: new error + retrieved incidents."""
    parts = [
        "## New error",
        result.query.strip(),
        f"(normalized signature: {result.normalized})",
        "",
        "## Similar past incidents (most similar first)",
    ]
    if not result.hits:
        parts.append("(none found above the similarity threshold)")
    for rank, hit in enumerate(result.hits, 1):
        meta = hit.metadata
        parts += [
            f"### Incident {hit.incident_id} (rank {rank}, similarity {hit.score:.2f})",
            hit.text,
        ]
        if meta.get("resolution"):
            parts.append(f"Known resolution: {meta['resolution']}")
        parts.append("")
    parts += ["## Task", RCA_INSTRUCTIONS]
    return "\n".join(parts)
