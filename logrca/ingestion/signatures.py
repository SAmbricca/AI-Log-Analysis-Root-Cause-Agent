"""Error detection and signature normalization.

A "signature" is an error message with volatile parts (timestamps, uuids, ids,
numbers, paths' variable segments) replaced by placeholders, so that repeated
occurrences of the same underlying failure group together even when the
concrete values differ.
"""

from __future__ import annotations

import re

from .models import LogEvent

# Log levels that mark an event as an error worth grouping into an incident.
ERROR_LEVELS = ("ERROR", "CRITICAL", "FATAL", "PANIC")

# Common textual markers when there's no explicit level token.
_ERROR_MARKERS = re.compile(
    r"\b(exception|traceback|error|failed|failure|timed? ?out|refused|denied|"
    r"unavailable|throttl\w*|5\d\d)\b",
    re.IGNORECASE,
)

_LEVEL_RE = re.compile(r"\b(TRACE|DEBUG|INFO|WARN(?:ING)?|ERROR|CRITICAL|FATAL|PANIC)\b")

# --- normalization patterns, applied in order ---
_NORMALIZERS: list[tuple[re.Pattern, str]] = [
    # request/trace/correlation id values (before hex — ids aren't always hex)
    (re.compile(
        r"((?:request[_-]?id|req[_-]?id|trace[_-]?id|correlation[_-]?id)[=:\s\"']+)"
        r"[0-9a-zA-Z-]{6,64}",
        re.IGNORECASE,
    ), r"\1<ID>"),
    # ISO timestamps
    (re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"),
     "<TIMESTAMP>"),
    # UUIDs
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
     "<UUID>"),
    # long hex ids (8+ chars)
    (re.compile(r"\b0x[0-9a-fA-F]+\b|\b[0-9a-fA-F]{8,}\b"), "<HEX>"),
    # IPs
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<IP>"),
    # durations / sizes then bare numbers
    (re.compile(r"\b\d+(?:\.\d+)?\s?(?:ms|s|sec|seconds|m|min|MB|KB|GB|bytes?)\b"), "<NUM>"),
    # all remaining digit runs — deliberately no \b so ids embedded in words
    # (img_2231, batch447) normalize too
    (re.compile(r"\d+"), "<NUM>"),
]

_WS = re.compile(r"\s+")


def event_level(event: LogEvent) -> str:
    """Extract the log level token from the message, or '' if none found."""
    m = _LEVEL_RE.search(event.message)
    return m.group(1) if m else ""


def is_error_event(event: LogEvent) -> bool:
    """True if the event looks like an error (explicit level or textual marker)."""
    level = event_level(event)
    if level:
        return level in ERROR_LEVELS
    return bool(_ERROR_MARKERS.search(event.message))


def signature_of(message: str) -> str:
    """Normalize an error message into a stable grouping signature."""
    sig = message.strip()
    for pattern, repl in _NORMALIZERS:
        sig = pattern.sub(repl, sig)
    sig = _WS.sub(" ", sig)
    # Drop a leading normalized timestamp/level prefix — it carries no signal.
    sig = re.sub(r"^<TIMESTAMP>\s*", "", sig)
    return sig[:300]


def title_of(signature: str) -> str:
    """Short human-readable label: first meaningful chunk of the signature."""
    # Strip level token and placeholders from the front for readability.
    t = re.sub(r"^(?:\[?(?:ERROR|CRITICAL|FATAL|PANIC)\]?[:\s-]*)", "", signature)
    return t[:80]
