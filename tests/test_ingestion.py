"""Phase 1 tests: signatures, detection, and incident grouping on sample data."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from logrca.ingestion import LogEvent, SampleLogSource, group_into_incidents
from logrca.ingestion.grouping import extract_request_id
from logrca.ingestion.signatures import is_error_event, signature_of

SAMPLE = Path(__file__).parent.parent / "data" / "sample_logs.json"


def _ev(msg: str, ts: str = "2026-07-01T12:00:00Z", group: str = "/app/x") -> LogEvent:
    return LogEvent(
        timestamp=datetime.fromisoformat(ts.replace("Z", "+00:00")),
        message=msg,
        log_group=group,
    )


# --- signatures ---

def test_signature_strips_volatile_parts():
    a = signature_of("ERROR Database connection pool exhausted: could not acquire connection within 5000 ms request_id=req-a1b2c3d4")
    b = signature_of("ERROR Database connection pool exhausted: could not acquire connection within 9999 ms request_id=req-zz88xx77")
    assert a == b


def test_signature_differs_for_different_errors():
    a = signature_of("ERROR Database connection pool exhausted")
    b = signature_of("ERROR Payment gateway timeout after 30 s")
    assert a != b


# --- detection ---

def test_error_detection_by_level():
    assert is_error_event(_ev("ERROR something broke"))
    assert not is_error_event(_ev("INFO all good"))


def test_warn_is_not_error_but_marker_text_is():
    assert not is_error_event(_ev("WARN slow response"))
    assert is_error_event(_ev("upstream connection refused"))


def test_request_id_extraction():
    assert extract_request_id("... request_id=req-a1b2c3d4 ...") == "req-a1b2c3d4"
    assert extract_request_id("... trace_id=trace-9f8e7d6c ...") == "trace-9f8e7d6c"
    assert extract_request_id("no ids here") == ""


# --- grouping on the committed sample file ---

def test_sample_file_groups_into_expected_incidents():
    events = list(SampleLogSource(SAMPLE).fetch())
    incidents = group_into_incidents(events)

    # 3 incidents: pool exhaustion 12:00, pool exhaustion 14:15 (same signature,
    # >5 min gap => separate incident), payment gateway timeout 14:21.
    assert len(incidents) == 3

    by_group = {}
    for inc in incidents:
        by_group.setdefault(inc.log_group, []).append(inc)

    checkout = sorted(by_group["/app/checkout"], key=lambda i: i.started_at)
    assert len(checkout) == 2
    assert checkout[0].signature == checkout[1].signature  # same underlying error
    assert checkout[0].error_count == 3
    assert checkout[1].error_count == 2
    assert "req-a1b2c3d4" in checkout[0].request_ids

    payments = by_group["/app/payments"]
    assert len(payments) == 1
    assert payments[0].error_count == 2
    assert "trace-9f8e7d6c" in payments[0].request_ids
    # context should include nearby non-error payment lines
    assert any("Capturing payment" in ev.message for ev in payments[0].context_events)


def test_gap_splitting():
    base = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
    events = [
        LogEvent(timestamp=base, message="ERROR boom", log_group="/g"),
        LogEvent(timestamp=base + timedelta(minutes=1), message="ERROR boom", log_group="/g"),
        LogEvent(timestamp=base + timedelta(minutes=30), message="ERROR boom", log_group="/g"),
    ]
    incidents = group_into_incidents(events)
    assert len(incidents) == 2
    assert incidents[0].error_count == 2
    assert incidents[1].error_count == 1


def test_incident_text_is_deterministic_and_informative():
    events = list(SampleLogSource(SAMPLE).fetch())
    incidents = group_into_incidents(events)
    text = incidents[0].to_text()
    assert "Error signature:" in text
    assert incidents[0].log_group in text
    assert text == incidents[0].to_text()  # deterministic
