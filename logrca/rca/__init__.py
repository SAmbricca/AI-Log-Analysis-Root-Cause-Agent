"""RCA: build a RAG prompt from retrieved incidents + the new error, draft a
root-cause summary. Free template backend by default; Claude opt-in. (Phase 4)"""

from .drafter import ClaudeDrafter, RcaDraft, RcaDrafter, TemplateDrafter, get_drafter
from .prompt import build_rca_prompt

__all__ = [
    "RcaDraft",
    "RcaDrafter",
    "TemplateDrafter",
    "ClaudeDrafter",
    "get_drafter",
    "build_rca_prompt",
]
