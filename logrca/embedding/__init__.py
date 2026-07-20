"""Embedding: local sentence-transformers wrapper turning IncidentDoc text into
vectors. (Phase 2)"""

from .encoder import DEFAULT_MODEL, Embedder, SentenceTransformerEmbedder

__all__ = ["DEFAULT_MODEL", "Embedder", "SentenceTransformerEmbedder"]
