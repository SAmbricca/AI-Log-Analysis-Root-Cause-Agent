"""Group raw log events into incident-level documents.

Strategy (per the architecture in CLAUDE.md):
1. Detect error events and normalize each into a signature.
2. Bucket error events by (log_group, signature).
3. Within a bucket, split into incident windows: a new incident starts when
   the gap since the previous error exceeds `gap`.
4. Attach nearby non-error events (same log group, within `context_window`
   of the incident span) as context, preferring same-request-id lines.
"""

from __future__ import annotations

import re
from datetime import timedelta

from .models import IncidentDoc, LogEvent, make_incident_id
from .signatures import is_error_event, signature_of, title_of

# request/trace id patterns commonly found in app logs
_REQUEST_ID_RE = re.compile(
    r"(?:request[_-]?id|req[_-]?id|trace[_-]?id|correlation[_-]?id)"
    r"[=:\s\"']+([0-9a-zA-Z-]{6,64})",
    re.IGNORECASE,
)

DEFAULT_GAP = timedelta(minutes=5)
DEFAULT_CONTEXT_WINDOW = timedelta(seconds=60)
MAX_CONTEXT_EVENTS = 12


def extract_request_id(message: str) -> str:
    m = _REQUEST_ID_RE.search(message)
    return m.group(1) if m else ""


def group_into_incidents(
    events: list[LogEvent],
    gap: timedelta = DEFAULT_GAP,
    context_window: timedelta = DEFAULT_CONTEXT_WINDOW,
) -> list[IncidentDoc]:
    """Turn a flat list of LogEvents into normalized IncidentDocs."""
    events = sorted(events, key=lambda e: e.timestamp)
    errors = [e for e in events if is_error_event(e)]
    non_errors = [e for e in events if not is_error_event(e)]

    # 1-2. bucket errors by (log_group, signature)
    buckets: dict[tuple[str, str], list[LogEvent]] = {}
    for ev in errors:
        key = (ev.log_group, signature_of(ev.message))
        buckets.setdefault(key, []).append(ev)

    incidents: list[IncidentDoc] = []
    for (log_group, signature), bucket in buckets.items():
        # 3. split the bucket into time windows separated by > gap
        for window in _split_by_gap(bucket, gap):
            started_at = window[0].timestamp
            ended_at = window[-1].timestamp
            request_ids = _unique(
                rid for ev in window if (rid := extract_request_id(ev.message))
            )
            context = _pick_context(
                non_errors,
                log_group=log_group,
                start=started_at - context_window,
                end=ended_at + context_window,
                request_ids=set(request_ids),
            )
            incidents.append(
                IncidentDoc(
                    incident_id=make_incident_id(log_group, signature, started_at),
                    signature=signature,
                    title=title_of(signature),
                    log_group=log_group,
                    started_at=started_at,
                    ended_at=ended_at,
                    error_events=window,
                    context_events=context,
                    request_ids=request_ids,
                )
            )

    incidents.sort(key=lambda i: i.started_at)
    return incidents


def _split_by_gap(events: list[LogEvent], gap: timedelta) -> list[list[LogEvent]]:
    windows: list[list[LogEvent]] = []
    current: list[LogEvent] = []
    for ev in events:
        if current and ev.timestamp - current[-1].timestamp > gap:
            windows.append(current)
            current = []
        current.append(ev)
    if current:
        windows.append(current)
    return windows


def _pick_context(
    non_errors: list[LogEvent],
    log_group: str,
    start,
    end,
    request_ids: set[str],
) -> list[LogEvent]:
    """Nearby non-error lines; same-request-id lines ranked first."""
    nearby = [
        ev
        for ev in non_errors
        if ev.log_group == log_group and start <= ev.timestamp <= end
    ]
    if request_ids:
        nearby.sort(
            key=lambda ev: (extract_request_id(ev.message) not in request_ids, ev.timestamp)
        )
    return nearby[:MAX_CONTEXT_EVENTS]


def _unique(items) -> list[str]:
    seen: dict[str, None] = {}
    for item in items:
        seen.setdefault(item)
    return list(seen)
