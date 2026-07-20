"""Data models for ingestion: raw log events and normalized incident documents.

An IncidentDoc is the retrieval unit for the whole pipeline — raw CloudWatch
events are grouped into incident windows and normalized here before embedding.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass(frozen=True)
class LogEvent:
    """A single raw log event, source-agnostic.

    Mirrors the useful subset of a CloudWatch FilterLogEvents record so the
    sample-data source and the real CloudWatch source produce the same shape.
    """

    timestamp: datetime  # always timezone-aware UTC
    message: str
    log_group: str = ""
    log_stream: str = ""

    @classmethod
    def from_cloudwatch(cls, raw: dict, log_group: str = "") -> "LogEvent":
        """Build from a CloudWatch FilterLogEvents event dict (ms epoch)."""
        return cls(
            timestamp=datetime.fromtimestamp(raw["timestamp"] / 1000, tz=timezone.utc),
            message=raw.get("message", "").rstrip("\n"),
            log_group=log_group,
            log_stream=raw.get("logStreamName", ""),
        )


@dataclass
class IncidentDoc:
    """A normalized incident-level document — the unit stored and retrieved.

    Groups one error signature's events within a time window, keeping the
    triggering error plus surrounding context lines.
    """

    incident_id: str
    signature: str                     # normalized error signature (grouping key)
    title: str                         # short human-readable label
    log_group: str
    started_at: datetime
    ended_at: datetime
    error_events: list[LogEvent] = field(default_factory=list)
    context_events: list[LogEvent] = field(default_factory=list)
    request_ids: list[str] = field(default_factory=list)
    resolution: str = ""               # filled in later if a fix is known

    @property
    def error_count(self) -> int:
        return len(self.error_events)

    def to_text(self) -> str:
        """Render the incident as the text that gets embedded.

        Deterministic, compact, and information-dense: signature first (it
        carries the most similarity signal), then representative error lines,
        then a little surrounding context.
        """
        lines = [
            f"Error signature: {self.signature}",
            f"Log group: {self.log_group}",
            f"Window: {self.started_at.isoformat()} -> {self.ended_at.isoformat()}",
            f"Error count: {self.error_count}",
        ]
        if self.request_ids:
            lines.append(f"Request ids: {', '.join(self.request_ids[:5])}")
        lines.append("Errors:")
        # Cap representative errors so huge incidents don't blow up embed input.
        for ev in self.error_events[:8]:
            lines.append(f"  {ev.message}")
        if self.context_events:
            lines.append("Context:")
            for ev in self.context_events[:8]:
                lines.append(f"  {ev.message}")
        if self.resolution:
            lines.append(f"Resolution: {self.resolution}")
        return "\n".join(lines)

    def metadata(self) -> dict:
        """Flat metadata dict for the vector store (Chroma wants scalars)."""
        return {
            "signature": self.signature,
            "title": self.title,
            "log_group": self.log_group,
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat(),
            "error_count": self.error_count,
            "request_ids": ",".join(self.request_ids[:20]),
            "resolution": self.resolution,
        }


def make_incident_id(log_group: str, signature: str, started_at: datetime) -> str:
    """Stable, deterministic id so re-indexing the same window upserts cleanly."""
    key = f"{log_group}|{signature}|{started_at.isoformat()}"
    return hashlib.sha256(key.encode()).hexdigest()[:16]
