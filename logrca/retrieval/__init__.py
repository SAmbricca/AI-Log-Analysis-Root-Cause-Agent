"""Retrieval: embed a new error and return the top-k most similar past
incidents from the vector store. (Phase 3)"""

from .search import RetrievalResult, search_similar

__all__ = ["RetrievalResult", "search_similar"]
