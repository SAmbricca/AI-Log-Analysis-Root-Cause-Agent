"""Ingestion: fetch log events, group into incident windows, normalize into
IncidentDoc objects. (Phase 1)

Public API:
    LogEvent, IncidentDoc          — data models
    SampleLogSource, CloudWatchLogSource — where events come from
    group_into_incidents           — events -> IncidentDocs
"""

from .grouping import group_into_incidents
from .models import IncidentDoc, LogEvent
from .sources import CloudWatchLogSource, SampleLogSource

__all__ = [
    "LogEvent",
    "IncidentDoc",
    "SampleLogSource",
    "CloudWatchLogSource",
    "group_into_incidents",
]
