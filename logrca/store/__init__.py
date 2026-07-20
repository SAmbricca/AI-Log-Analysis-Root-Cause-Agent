"""Store: persistent Chroma collection of IncidentDoc + embedding + metadata,
behind a thin swappable interface. (Phase 2)"""

from .base import IncidentStore, StoredIncident
from .chroma_store import ChromaIncidentStore

__all__ = ["IncidentStore", "StoredIncident", "ChromaIncidentStore"]
