"""The threshold rules of `signals.py` (delivery 6, B1): each signal fires and does not
fire at its limits, the sample floor holds, a missing bucket counts as zero, the streak
begins at the first violating bucket of the run that reaches the watermark, and the
severity of section 5 only rises. Pure tests: no I/O, no database, no LLM. The defaults
are not calibrated; nothing here touches a real GCP."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from soren_diagnosis_engine.signals import (
    BACKLOG_CRITICAL_MULTIPLE,
    BACKLOG_SECONDS,
    ERROR_CRITICAL_CALLS,
    ERROR_CRITICAL_RATE,
    ERRORS_THRESHOLD_PCT,
    LATENCY_HIGH_MULTIPLE,
    LATENCY_MINUTES,
    LATENCY_P95_MS,
    NON_PRODUCTION_CEILING,
    SIGNALS,
    STOPPED_CRITICAL_MULTIPLE,
    STOPPED_MINUTES,
    TIMEOUT_COUNT,
    TIMEOUT_HIGH_COUNT,
    VOLUME_HIGH_MULTIPLE,
    Breach,
    breach,
    params,
    rate,
    severity,
    window,
)

NOW = datetime(2026, 12, 17, 14, 10, tzinfo=UTC)


def point(start: datetime, **values: Any) -> dict[str, Any]:
    """One `soren.service_metrics` row: `bucket_start` is when the bucket begins, as the
    connector stores it (the Monitoring `endTime` minus the bucket length)."""
    return {
        "source": "monitoring",
        "bucket_start": start.isoformat(),
        "bucket_seconds": 300,
        "request_count": 10,
        "latency_p95_ms": 100,
        "error_count": 0,
        "timeout_count": 0,
        **values,
    }


def stream(seconds: int = 300, count: int = 20, **values: Any) -> list[dict[str, Any]]:
    """Closed buckets before `NOW`, oldest last: starts at `NOW - k * seconds` for
    `k` in 1..count."""
    return [point(NOW - timedelta(seconds=k * seconds), **values) for k in range(1, count + 1)]


def fire(
    kind: str,
    points: Sequence[Mapping[str, Any]],
    custom: Mapping[str, Any] | None = None,
    until: datetime | None = NOW,
    **kw: Any,
) -> Breach | None:
    return breach(points, kind, custom, until, **kw)


def test_the_six_signals_have_a_catalog() -> None:
    assert set(SIGNALS) == {"latency", "errors", "timeout", "stopped", "volume", "backlog"}


def test_params_merge_the_defaults_with_the_overrides() -> None:
    for kind in SIGNALS:
        assert params(kind) == params(kind, {})
    assert params("latency", {"p95_ms": 5000})["p95_ms"] == 5000
    # Volume has no default limit, only a default window: without a limit it stays off.
    assert params("volume") == {"minutes": 10}


def test_latency_fires_at_the_default_and_skips_below_the_sample_floor() -> None:
    # The window is the last 2 buckets of 300 s (10 minutes): 24 calls, both above 2000 ms.
    found = fire("latency", stream(count=2, request_count=12, latency_p95_ms=2500))
    assert found is not None
    assert found.kind == "latency"
    assert found.observed == 2500
    assert found.threshold == LATENCY_P95_MS
    assert found.unit == "ms"
    assert found.window_minutes == LATENCY_MINUTES
    # The streak began when the oldest violating bucket of the window began.
    assert found.streak_start == (NOW - timedelta(minutes=10)).isoformat()
    # 8 calls: below the floor of 10, no breach even with the p95 up.
    assert fire("latency", stream(count=2, request_count=4, latency_p95_ms=2500)) is None


def test_latency_at_the_exact_limit_does_not_fire() -> None:
    assert fire("latency", stream(count=2, latency_p95_ms=2001)) is not None
    assert fire("latency", stream(count=2, latency_p95_ms=2000)) is None
    assert fire("latency", stream(count=2, latency_p95_ms=1999)) is None


def test_latency_with_60s_buckets_and_a_shorter_window() -> None:
    # 5 minutes of 60 s buckets: the 5 closed buckets from 14:05 to 14:10.
    points = stream(seconds=60, count=5, latency_p95_ms=2500)
    found = fire("latency", points, {"bucket_seconds": 60, "minutes": 5})
    assert found is not None
    assert found.window_minutes == 5
    assert found.streak_start == (NOW - timedelta(minutes=5)).isoformat()


def test_latency_window_shorter_than_one_bucket_is_one_bucket() -> None:
    # 1 minute with 900 s buckets: one bucket, the one that closed at the watermark.
    points = stream(seconds=900, count=1, latency_p95_ms=2500)
    found = fire("latency", points, {"bucket_seconds": 900, "minutes": 1})
    assert found is not None
    assert found.streak_start == (NOW - timedelta(seconds=900)).isoformat()


def test_errors_fire_above_5_percent_and_skip_the_sample_floor() -> None:
    # Two buckets of 200 calls and 11 errors: 22 in 400, 5.5%.
    found = fire("errors", stream(request_count=200, error_count=11))
    assert found is not None
    assert found.observed == pytest.approx(5.5)
    assert found.threshold == ERRORS_THRESHOLD_PCT
    assert found.unit == "percent"
    # Exactly 5% does not fire.
    assert fire("errors", stream(request_count=200, error_count=10)) is None
    # 8 calls: below the floor of 10, even at 100% of errors.
    assert fire("errors", stream(request_count=4, error_count=4)) is None


def test_errors_critical_comes_only_from_magnitude() -> None:
    # In prd the magnitude reaches critical; outside prd the option-B cap holds it back
    # (see test_outside_prd_the_ceiling_is_medium).
    assert severity("errors", 25, 5, "prd", sample=ERROR_CRITICAL_CALLS) == "critical"
    assert severity("errors", 24.9, 5, "prd", sample=ERROR_CRITICAL_CALLS) == "high"
    assert severity("errors", 25, 5, "prd", sample=ERROR_CRITICAL_CALLS - 1) == "high"
    # Without the sample the magnitude branch never sees the calls: high.
    assert severity("errors", 25, 5, "prd") == "high"
    # A magnitude critical survives production: the environment bump never lowers it.
    assert severity("errors", 30, 5, "prd", sample=ERROR_CRITICAL_CALLS) == "critical"


def test_timeout_fires_at_three_responses_not_at_two() -> None:
    # Two buckets with one 504 each: 2 in the window, below the default of 3.
    assert fire("timeout", stream(timeout_count=1)) is None

    # Exactly 3, spread over 60 s buckets inside the 10-minute window. The newest bucket
    # comes first in the stream.
    def timed(count: int) -> list[dict[str, Any]]:
        rows = stream(seconds=60, count=10)
        for k in range(count):
            rows[k]["timeout_count"] = 1
        return rows

    found = fire("timeout", timed(3), {"bucket_seconds": 60, "minutes": 10})
    assert found is not None
    assert found.kind == "timeout"
    assert found.observed == 3
    assert found.threshold == TIMEOUT_COUNT
    assert found.unit == "count"
    # Two responses: no breach.
    assert fire("timeout", timed(2), {"bucket_seconds": 60, "minutes": 10}) is None


def test_timeout_goes_high_at_ten_in_the_window() -> None:
    # Outside prd the option-B cap keeps the 10 timeouts at medium.
    assert severity("timeout", 10, 3, "prd") == "high"
    assert severity("timeout", TIMEOUT_HIGH_COUNT - 1, 3, "dev") == "medium"
    assert severity("timeout", 3, 3, "prd") == "high"


def test_stopped_stays_off_unless_the_caller_turns_it_on() -> None:
    # Calls in the window: not a stop, on or off.
    busy = stream(request_count=100)
    assert fire("stopped", busy, stopped_enabled=True) is None
    assert fire("stopped", busy) is None
    # Off by default: an empty window alone opens nothing.
    assert fire("stopped", [], stopped_enabled=False) is None


def test_stopped_fires_when_the_window_is_zero_and_the_service_was_alive() -> None:
    # Calls 45 minutes ago, nothing since: the window has no row, and the streak began at
    # the last bucket with calls.
    found = fire(
        "stopped", [point(NOW - timedelta(minutes=45), request_count=100)], stopped_enabled=True
    )
    assert found is not None
    assert found.kind == "stopped"
    assert found.observed == 0
    assert found.threshold == STOPPED_MINUTES
    assert found.unit == "count"
    assert found.window_minutes == 30
    assert found.streak_start == (NOW - timedelta(minutes=45)).isoformat()
    # No call anywhere in the lookback: nothing proves the service ever ran, so no stop.
    assert fire("stopped", [], stopped_enabled=True) is None


def test_stopped_critical_comes_after_four_times_the_minutes() -> None:
    # 240 min stopped: 8 x the 30 default, critical in prd (magnitude).
    assert severity("stopped", STOPPED_CRITICAL_MULTIPLE * 30, 30, "prd") == "critical"
    assert severity("stopped", STOPPED_CRITICAL_MULTIPLE * 30 - 1, 30, "prd") == "high"
    assert severity("stopped", 45, 30, "prd") == "high"


def test_volume_stays_off_without_a_limit_and_needs_min_below_max() -> None:
    points = stream(request_count=60)
    # No limits: off, whatever the traffic.
    assert fire("volume", points) is None
    assert fire("volume", points, {}) is None
    # An inverted range never fires.
    assert fire("volume", points, {"min_requests": 100, "max_requests": 10}) is None


def test_volume_fires_on_both_sides_but_zero_is_a_stop() -> None:
    limits = {"min_requests": 10, "max_requests": 100}
    # Above the maximum: 120 calls in the window.
    found = fire("volume", stream(request_count=60), limits)
    assert found is not None
    assert found.observed == 120
    assert found.threshold == 100
    assert found.unit == "count"
    # Below the minimum, with calls: 6 calls.
    low = fire("volume", stream(request_count=3), limits)
    assert low is not None
    assert low.observed == 6
    assert low.threshold == 10
    # Inside the range: nothing.
    assert fire("volume", stream(request_count=5), limits) is None
    # Zero calls: the stopped rule owns it, never a volume breach.
    assert fire("volume", stream(request_count=0), limits) is None


def test_backlog_fires_on_the_most_recent_closed_bucket() -> None:
    # The gauge lives in the bucket that closed at the watermark.
    found = fire("backlog", [point(NOW - timedelta(seconds=300), oldest_unacked_seconds=360)])
    assert found is not None
    assert found.kind == "backlog"
    assert found.observed == 360
    assert found.threshold == BACKLOG_SECONDS
    assert found.unit == "seconds"
    # A bucket that has not closed yet never counts.
    assert fire("backlog", [point(NOW, oldest_unacked_seconds=360)]) is None


def test_rows_of_other_sources_never_count() -> None:
    logging_rows = [
        {**row, "source": "logging", "request_count": 100, "error_count": 50} for row in stream()
    ]
    # Logging rows never feed a rate, and the missing monitoring buckets count as zero
    # calls: below the floor, no breach.
    assert fire("errors", logging_rows + stream(request_count=0)) is None
    # A stop needs a monitoring row with calls; a logging row does not prove life.
    assert fire("stopped", logging_rows, stopped_enabled=True) is None


def test_rate_is_the_window_share_and_an_empty_window_is_not_a_rate() -> None:
    assert rate([]) == 0.0
    assert rate(stream(request_count=0)) == 0.0
    assert rate(stream(request_count=10, error_count=1)) == pytest.approx(10.0)


def test_streak_begins_at_the_first_bucket_of_the_ongoing_run() -> None:
    # Errors only in the newest 3 of the 10 buckets of the window (60 s each), at 6%.
    points = stream(seconds=60, count=10)
    for row in points:
        if NOW - datetime.fromisoformat(row["bucket_start"]) <= timedelta(minutes=3):
            row["error_count"] = 2
    found = fire("errors", points, {"bucket_seconds": 60, "minutes": 10})
    assert found is not None
    assert found.streak_start == (NOW - timedelta(minutes=3)).isoformat()


def test_streak_never_older_than_six_hours() -> None:
    # A 12-hour window of violating buckets: the streak still starts at most 6 h back.
    points = stream(count=144, error_count=1)
    found = fire("errors", points, {"minutes": 720})
    assert found is not None
    assert datetime.fromisoformat(found.streak_start) >= NOW - timedelta(hours=6)


def test_backfill_never_fires() -> None:
    assert fire("latency", stream(latency_p95_ms=2500), until=None) is None


def test_window_never_fewer_than_one_bucket() -> None:
    _, starts = window(stream(), NOW, 300, 1)
    assert len(starts) == 1
    _, starts = window(stream(), NOW, 300, 0.5)
    assert len(starts) == 1


def test_severity_only_rises_and_prd_caps_the_bump_at_high() -> None:
    # Outside prd even a magnitude high stays at the ceiling (option B).
    assert severity("latency", 6000, 2000, "hml") == NON_PRODUCTION_CEILING
    assert severity("latency", 6000, 2000, "prd") == "high"
    assert severity("latency", 100, 2000, "hml") == "medium"
    assert severity("latency", 100, 2000, "prd") == "high"
    # A previous severity is never undone by an evaluation, bump or cap alike: the cap is
    # applied before `previous`.
    assert severity("latency", 6000, 2000, "hml", previous="critical") == "critical"
    assert severity("latency", 100, 2000, "hml", previous="high") == "high"
    assert severity("latency", 100, 2000, "hml", previous="low") == "medium"
    assert severity("latency", 100, 2000, "prd") != "critical"
    assert severity("backlog", 3600, 300, "prd") == "critical"
    assert severity("backlog", 900, 300, "prd") == "high"
    assert severity("backlog", 100, 300, "prd") == "high"


def test_outside_prd_the_ceiling_is_medium() -> None:
    # Option B (2026-12-18): every magnitude stays under the cap outside `prd`, in dev,
    # hml, and any other environment (an unknown one, such as stg, caps too).
    magnitude = {
        "errors": (25, 5, ERROR_CRITICAL_CALLS),
        "stopped": (STOPPED_CRITICAL_MULTIPLE * 30, 30, 0),
        "timeout": (TIMEOUT_HIGH_COUNT, 3, 0),
        "latency": (LATENCY_HIGH_MULTIPLE * LATENCY_P95_MS, LATENCY_P95_MS, 0),
        "volume": (VOLUME_HIGH_MULTIPLE * 100, 100, 0),
        "backlog": (BACKLOG_CRITICAL_MULTIPLE * 300, 300, 0),
    }
    for kind, (observed, threshold, sample) in magnitude.items():
        for environment in ("dev", "hml", "stg"):
            if kind == "errors":
                level = severity(kind, observed, threshold, environment, sample=sample)
            else:
                level = severity(kind, observed, threshold, environment, low_limit=100)
            assert level == NON_PRODUCTION_CEILING, (kind, environment)


def test_the_cap_never_downgrades_and_prd_lifts_the_next_evaluation() -> None:
    # An open incident keeps its severity even when the magnitude would be lower: the
    # `previous` wins over the ceiling (the cap never downgrades).
    assert severity("errors", 5.5, 5, "dev", previous="high") == "high"
    assert severity("latency", 100, 2000, "dev", previous="critical") == "critical"
    # The Integration moves to prd: the next evaluation climbs past the cap.
    assert severity("errors", 5.5, 5, "prd", previous="medium") == "high"


def test_severity_per_signal_and_environment() -> None:
    # Errors: high by default in prd, critical only at 25% with 50 calls.
    assert severity("errors", 5.5, 5, "prd") == "high"
    assert severity("errors", 25, 5, "prd", sample=50) == "critical"
    # Timeout: medium, high at 10, and production lifts medium to high.
    assert severity("timeout", 3, 3, "prd") == "high"
    assert severity("timeout", 10, 3, "prd") == "high"
    # Volume: medium, high at 3x on either side, and the low side needs its own limit.
    assert severity("volume", 300, 100, "prd") == "high"
    assert severity("volume", 33, 100, "prd", low_limit=100) == "high"
    assert severity("volume", 34, 100, "hml", low_limit=100) == "medium"
    assert severity("volume", 34, 100, "prd", low_limit=100) == "high"
    # Stopped: high from the start in prd, critical only at 4x the minutes.
    assert severity("stopped", 240, 30, "prd") == "critical"
    assert severity("stopped", 10, 30, "prd") == "high"


def test_the_guide_document_mirrors_the_module() -> None:
    """`docs/guia/gcp-signals.md` repeats the defaults and the severity proposal; this test
    fails when the two diverge."""
    guide = Path(__file__).parents[3].joinpath("docs", "guia", "gcp-signals.md").read_text()
    assert "Defaults not calibrated" in guide
    assert "Not tested against real GCP" in guide
    for kind in SIGNALS:
        assert f"`{kind}`" in guide
    for value in (
        LATENCY_P95_MS,
        ERRORS_THRESHOLD_PCT,
        TIMEOUT_COUNT,
        STOPPED_MINUTES,
        BACKLOG_SECONDS,
        ERROR_CRITICAL_RATE,
        ERROR_CRITICAL_CALLS,
        STOPPED_CRITICAL_MULTIPLE,
        TIMEOUT_HIGH_COUNT,
        LATENCY_HIGH_MULTIPLE,
        VOLUME_HIGH_MULTIPLE,
        BACKLOG_CRITICAL_MULTIPLE,
    ):
        assert str(int(value)) in guide
