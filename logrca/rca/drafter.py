"""RCA drafter backends behind one interface (cost policy: free-first).

- TemplateDrafter: free, deterministic, no network. Assembles a structured RCA
  directly from the retrieved incidents. Default backend.
- ClaudeDrafter: real LLM drafting via the Anthropic API. Opt-in — used only
  when explicitly selected and ANTHROPIC_API_KEY is set.

Both consume the same RetrievalResult and the same prompt/context, so swapping
backends is a config change, not a pipeline change.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Protocol

from ..retrieval import RetrievalResult
from .prompt import SYSTEM_PROMPT, build_rca_prompt

DEFAULT_RCA_MODEL = "claude-sonnet-5"


@dataclass
class RcaDraft:
    text: str          # the drafted RCA
    backend: str       # "template" or "claude:<model>"
    prompt: str        # the exact RAG prompt (for transparency/debugging)


class RcaDrafter(Protocol):
    def draft(self, result: RetrievalResult) -> RcaDraft: ...


class TemplateDrafter:
    """Free deterministic backend: structured RCA from retrieval evidence.

    No LLM — it can't invent causal reasoning, so it presents the evidence
    (signatures, similarity scores, known resolutions) in RCA shape and is
    explicit about what a human (or Claude, once enabled) should judge.
    """

    def draft(self, result: RetrievalResult) -> RcaDraft:
        prompt = build_rca_prompt(result)
        hits = result.hits
        lines = ["# RCA draft (template backend - no LLM used)", ""]

        lines += ["## 1. Summary",
                  f"New error observed: {result.normalized}"]
        if hits:
            lines.append(
                f"{len(hits)} similar past incident(s) found; "
                f"best similarity {hits[0].score:.2f}."
            )
        else:
            lines.append("No similar past incidents found above the threshold.")
        lines.append("")

        lines.append("## 2. Likely root cause")
        if hits and hits[0].score >= 0.6:
            top = hits[0]
            lines.append(
                f"Probably the same failure mode as incident {top.incident_id} "
                f"(similarity {top.score:.2f}): {top.metadata.get('title', '')}"
            )
            if top.metadata.get("resolution"):
                lines.append(f"That incident's known resolution: {top.metadata['resolution']}")
        elif hits:
            lines.append(
                "Weak matches only - past incidents are related at best; "
                "treat this as a possibly new failure mode."
            )
        else:
            lines.append("Unknown - no comparable history. Treat as a new failure mode.")
        lines.append("")

        lines.append("## 3. Evidence")
        for rank, hit in enumerate(hits, 1):
            meta = hit.metadata
            lines.append(
                f"- #{rank} incident {hit.incident_id} (similarity {hit.score:.2f}, "
                f"log group {meta.get('log_group', '?')}, "
                f"{meta.get('error_count', '?')} errors, "
                f"window {meta.get('started_at', '?')} -> {meta.get('ended_at', '?')})"
            )
        if not hits:
            lines.append("- (none)")
        lines.append("")

        lines += ["## 4. Suggested next steps"]
        steps = ["Confirm the new error's log group and blast radius (how many requests affected)."]
        if hits and hits[0].metadata.get("resolution"):
            steps.append(f"Check whether the past resolution applies: {hits[0].metadata['resolution']}")
        if hits:
            steps.append("Compare the new error's context lines with the top incident's context.")
        steps.append("If no past incident matches, escalate as a new failure mode.")
        lines += [f"{i}. {s}" for i, s in enumerate(steps, 1)]
        lines.append("")

        lines.append("## 5. Confidence")
        if hits and hits[0].score >= 0.6:
            lines.append("Medium - strong similarity to past incidents, but no causal "
                         "reasoning was applied (template backend).")
        else:
            lines.append("Low - little or no similar history to draw on.")

        return RcaDraft(text="\n".join(lines), backend="template", prompt=prompt)


class ClaudeDrafter:
    """Real LLM backend. Requires ANTHROPIC_API_KEY; costs money per call."""

    def __init__(self, model: str | None = None, max_tokens: int = 1024):
        if not os.getenv("ANTHROPIC_API_KEY"):
            raise RuntimeError(
                "ClaudeDrafter requires ANTHROPIC_API_KEY in the environment. "
                "Use the default template backend for free operation."
            )
        # Lazy import: anthropic isn't needed for the free path.
        from anthropic import Anthropic

        self.model = model or os.getenv("LOGRCA_RCA_MODEL", DEFAULT_RCA_MODEL)
        self.max_tokens = max_tokens
        self._client = Anthropic()

    def draft(self, result: RetrievalResult) -> RcaDraft:
        prompt = build_rca_prompt(result)
        response = self._client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(block.text for block in response.content if block.type == "text")
        return RcaDraft(text=text, backend=f"claude:{self.model}", prompt=prompt)


def get_drafter(backend: str = "template") -> RcaDrafter:
    """Factory: 'template' (free, default) or 'claude' (opt-in, needs API key)."""
    if backend == "template":
        return TemplateDrafter()
    if backend == "claude":
        return ClaudeDrafter()
    raise ValueError(f"unknown RCA backend: {backend!r} (expected 'template' or 'claude')")
