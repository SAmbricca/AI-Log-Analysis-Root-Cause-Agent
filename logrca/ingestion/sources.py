"""Log sources: where raw LogEvents come from.

Two implementations behind one tiny protocol:
- SampleLogSource: reads a JSON file from disk — no AWS, no dependencies.
- CloudWatchLogSource: real CloudWatch via boto3, imported lazily so the
  sample-data path works without boto3 installed or AWS configured.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Protocol

from .models import LogEvent


class LogSource(Protocol):
    """Anything that can yield LogEvents for a log group and time range."""

    def fetch(
        self,
        log_group: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> Iterable[LogEvent]: ...


class SampleLogSource:
    """Reads log events from a local JSON file.

    Expected format — a list of objects:
      [{"timestamp": "2026-07-01T12:00:00Z", "message": "...",
        "log_group": "/app/checkout", "log_stream": "web-1"}, ...]
    `timestamp` may also be a unix epoch in milliseconds (CloudWatch style).
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def fetch(
        self,
        log_group: str = "",
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> Iterable[LogEvent]:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        for item in raw:
            ev = _parse_sample_event(item)
            if log_group and ev.log_group != log_group:
                continue
            if start and ev.timestamp < start:
                continue
            if end and ev.timestamp > end:
                continue
            yield ev


def _parse_sample_event(item: dict) -> LogEvent:
    ts = item["timestamp"]
    if isinstance(ts, (int, float)):
        timestamp = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
    else:
        timestamp = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
    return LogEvent(
        timestamp=timestamp,
        message=item["message"].rstrip("\n"),
        log_group=item.get("log_group", ""),
        log_stream=item.get("log_stream", ""),
    )


class CloudWatchLogSource:
    """Fetches events from AWS CloudWatch Logs via boto3 FilterLogEvents.

    boto3 is imported inside __init__ so this module can be imported (and the
    sample source used) without boto3 installed.
    """

    def __init__(self, region: str | None = None, filter_pattern: str = ""):
        import boto3  # lazy: only needed when actually talking to AWS

        self._client = boto3.client("logs", region_name=region)
        self.filter_pattern = filter_pattern

    def fetch(
        self,
        log_group: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> Iterable[LogEvent]:
        kwargs: dict = {"logGroupName": log_group}
        if start:
            kwargs["startTime"] = int(start.timestamp() * 1000)
        if end:
            kwargs["endTime"] = int(end.timestamp() * 1000)
        if self.filter_pattern:
            kwargs["filterPattern"] = self.filter_pattern

        paginator = self._client.get_paginator("filter_log_events")
        for page in paginator.paginate(**kwargs):
            for raw in page.get("events", []):
                yield LogEvent.from_cloudwatch(raw, log_group=log_group)
