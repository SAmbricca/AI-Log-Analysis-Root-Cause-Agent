"""Local embedding wrapper over sentence-transformers.

The model is loaded lazily on first use (import + load are slow), and the
model name comes from LOGRCA_EMBEDDING_MODEL (default all-MiniLM-L6-v2 —
small, fast, CPU-friendly). Swapping to a larger model is a config change,
not a code change.
"""

from __future__ import annotations

import os
from typing import Protocol

DEFAULT_MODEL = "all-MiniLM-L6-v2"


class Embedder(Protocol):
    """Anything that can turn texts into vectors (lets tests stub the model)."""

    def encode(self, texts: list[str]) -> list[list[float]]: ...


class SentenceTransformerEmbedder:
    """Embeds text with a local sentence-transformers model. No API, no cost."""

    def __init__(self, model_name: str | None = None):
        self.model_name = model_name or os.getenv("LOGRCA_EMBEDDING_MODEL", DEFAULT_MODEL)
        self._model = None  # loaded on first encode

    def _load(self):
        if self._model is None:
            # Keep HF Hub noise out of CLI output: no telemetry pings, no
            # progress bars (their \r overwrites our own stdout lines).
            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
            os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
            os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")

            # Lazy: importing sentence_transformers pulls in torch (~seconds).
            from sentence_transformers import SentenceTransformer

            try:
                # Cached model: load fully offline — no network round-trip, no
                # "unauthenticated requests to the HF Hub" warning.
                self._model = SentenceTransformer(self.model_name, local_files_only=True)
            except Exception:
                # First run only: download from the Hub.
                self._model = SentenceTransformer(self.model_name)
        return self._model

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._load()
        vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        return [v.tolist() for v in vectors]
