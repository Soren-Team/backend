"""Threshold rules over the `soren.service_metrics` points of one service (delivery 6, B1):
pure data and pure functions. No I/O, no global clock (`now` is a parameter), and no AI: the
rules detect, the AI explains (delivery 7).

The defaults below are the member's decision of 2026-12-17, never measured in a real
environment: **defaults not calibrated**. They live here as named constants and in
`docs/guia/gcp-signals.md`.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from soren_diagnosis_engine.rules.base import SEVERITIES, Severity

SIGNALS: tuple[str, ...] = ("latency", "errors", "timeout", "stopped", "volume", "backlog")
# The signals a metrics collector can feed (Cloud Run only in this delivery). `backlog` is
# implemented and tested with simulated data, but nothing feeds it yet: the API does not
# offer it and the screens do not show it, until a Pub/Sub collector exists.
COLLECTED: tuple[str, ...] = ("latency", "errors", "timeout", "stopped", "volume")
UNITS: dict[str, str] = {
    "latency": "ms",
    "errors": "percent",
    "timeout": "count",
    "stopped": "count",
    "volume": "count",
    "backlog": "seconds",
}

# Defaults (not calibrated; the member decides them when the real data says so).
LATENCY_P95_MS = 2000
LATENCY_MINUTES = 10
LATENCY_MIN_REQUESTS = 10
ERRORS_THRESHOLD_PCT = 5
ERRORS_MINUTES = 10
ERRORS_MIN_REQUESTS = 10
TIMEOUT_COUNT = 3
TIMEOUT_MINUTES = 10
STOPPED_MINUTES = 30
BACKLOG_SECONDS = 300

# Accepted ranges: the API validates these; the database only checks type and size.
RANGES: dict[str, dict[str, tuple[float, float]]] = {
    "latency": {"p95_ms": (100, 600000), "minutes": (5, 120), "min_requests": (1, 100000)},
    "errors": {"threshold_pct": (1, 100), "minutes": (5, 120), "min_requests": (1, 10000)},
    "timeout": {"count": (1, 1000), "minutes": (5, 120)},
    "stopped": {"minutes": (15, 1440)},
    "volume": {"min_requests": (1, 100000), "max_requests": (1, 100000), "minutes": (5, 1440)},
    "backlog": {"oldest_unacked_seconds": (60, 86400)},
}

DEFAULTS: dict[str, dict[str, float]] = {
    "latency": {
        "p95_ms": LATENCY_P95_MS,
        "minutes": LATENCY_MINUTES,
        "min_requests": LATENCY_MIN_REQUESTS,
    },
    "errors": {
        "threshold_pct": ERRORS_THRESHOLD_PCT,
        "minutes": ERRORS_MINUTES,
        "min_requests": ERRORS_MIN_REQUESTS,
    },
    "timeout": {"count": TIMEOUT_COUNT, "minutes": TIMEOUT_MINUTES},
    "stopped": {"minutes": STOPPED_MINUTES},
    # Volume starts OFF: no default limit exists, so it cannot be enabled without one. The
    # window still has a default; only the limits are missing.
    "volume": {"minutes": 10},
    "backlog": {"oldest_unacked_seconds": BACKLOG_SECONDS},
}

# What each signal does without a row in `signal_settings` (section 4.2, "on by default"):
# the member turns `stopped` and `volume` on per integration; the rest are on.
DEFAULT_ENABLED: dict[str, bool] = {
    "latency": True,
    "errors": True,
    "timeout": True,
    "stopped": False,
    "volume": False,
    "backlog": True,
}


@dataclass(frozen=True)
class Breach:
    """One sustained violation: the observed value against the threshold, the window the
    violation needs to stay up, and the bucket where the violating streak began (the
    incident's first breach)."""

    kind: str
    observed: float
    threshold: float
    unit: str
    window_minutes: int
    streak_start: str


def params(kind: str, custom: Mapping[str, Any] | None = None) -> dict[str, float]:
    """The effective parameters: the defaults with the integration's overrides on top. The
    caller validates the ranges; this only merges."""
    return {**DEFAULTS[kind], **(custom or {})}


def found_buckets(points: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The closed buckets keyed by `bucket_start`. The connector writes a point per service and
    window only when the Monitoring answers with a series: a window without calls produces no
    row. A missing bucket counts as zero calls wherever a rule sums."""
    found: dict[str, Mapping[str, Any]] = {}
    for point in points:
        if point.get("source") != "monitoring":
            continue
        found[str(point.get("bucket_start"))] = point
    return found


def window(
    points: Sequence[Mapping[str, Any]], until: datetime, seconds: int, minutes: float
) -> tuple[dict[str, Mapping[str, Any]], list[datetime]]:
    """The `n = ceil(minutes * 60 / bucket_seconds)` closed buckets before the watermark,
    never fewer than one (`minutes` shorter than a bucket is one bucket). The connector
    stores the instant a bucket begins (`endTime - bucket_seconds`), so the closed buckets
    start at `until - k * seconds` for `k` in 1..n: the bucket that starts at `until` is
    still open and never counts. Returns the rows found and the bucket starts, newest
    first."""
    n = max(1, math.ceil(minutes * 60 / seconds))
    starts = [until - timedelta(seconds=k * seconds) for k in range(1, n + 1)]
    found = found_buckets(points)
    return found, starts


def number(values: Sequence[Mapping[str, Any]], column: str) -> float:
    """The sum of a numeric column over the rows, with a missing bucket counting as zero."""
    total = 0.0
    for row in values:
        value = row.get(column)
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        total += value
    return total


def rate(values: Sequence[Mapping[str, Any]]) -> float:
    """The error rate of the window in percent; a window with no calls is not a rate."""
    requests = number(values, "request_count")
    return 100.0 * number(values, "error_count") / requests if requests else 0.0


def _value(row: Mapping[str, Any], column: str) -> float:
    value = row.get(column)
    return value if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


# The per-bucket predicates of the continuous streak: latency counts every bucket above the
# limit, errors and timeout the buckets that contributed, volume every bucket outside the
# range. `stopped` is an absence: its streak is empty by definition.
STREAKS: dict[str, Any] = {
    "latency": lambda row, settings: _value(row, "latency_p95_ms") > settings["p95_ms"],
    "errors": lambda row, settings: _value(row, "error_count") > 0,
    "timeout": lambda row, settings: _value(row, "timeout_count") > 0,
    "volume": lambda row, settings: _volume_outside(row, settings),
    "stopped": lambda row, settings: False,
    "backlog": lambda row, settings: (
        _value(row, "oldest_unacked_seconds") > settings["oldest_unacked_seconds"]
    ),
}


def _volume_outside(row: Mapping[str, Any], settings: Mapping[str, Any]) -> bool:
    calls = _value(row, "request_count")
    # Zero is a stop, not a volume dip (the stopped rule owns it): a window without calls
    # never reads as a volume breach, and the below-the-minimum side needs calls to exist.
    if calls <= 0:
        return False
    low, high = settings.get("min_requests"), settings.get("max_requests")
    if high is not None and calls > high:
        return True
    return low is not None and calls < low


def breach(
    points: Sequence[Mapping[str, Any]],
    kind: str,
    custom: Mapping[str, Any] | None,
    until: datetime | None,
    *,  # The member turns `stopped` on per integration; the caller says so.
    stopped_enabled: bool = False,
) -> Breach | None:
    """The sustained violation of one signal, or None. The window ends at the watermark; a
    historical violation read on the backfill never opens an incident (RF13): the backfill
    passes `until=None` and nothing is evaluated. The 7-day lookback of `stopped` needs the
    caller to pass the points of those days."""
    if until is None or kind not in DEFAULTS:
        return None
    settings = params(kind, custom)
    seconds = int((custom or {}).get("bucket_seconds") or 300)
    if seconds not in (60, 300, 900):
        return None
    if kind == "backlog":
        found = found_buckets(points)
        # The gauge of the most recent closed bucket.
        ends = [until - timedelta(seconds=seconds)]
    else:
        found, ends = window(points, until, seconds, settings["minutes"])
    rows = [found.get(end.isoformat(), {}) for end in ends]
    result = _observed(kind, rows, settings, points, stopped_enabled)
    if result is None:
        return None
    observed, threshold = result
    if kind == "stopped":
        # An absence has no violating bucket: the streak began at the last bucket with
        # calls, which the caller passes with the 7-day lookback.
        start = max(
            (
                str(row["bucket_start"])
                for row in points
                if row.get("source") == "monitoring" and _value(row, "request_count") > 0
            ),
            default=None,
        )
    else:
        start = _streak(found, kind, settings, until, seconds)
        if start is None:
            # The window fired as a whole but no single bucket carries a run (a sum-based
            # signal, such as `volume` over its window sum): the violation began with the
            # window itself.
            start = ends[-1].isoformat()
    if start is None:
        return None
    return Breach(
        kind=kind,
        observed=observed,
        threshold=threshold,
        unit=UNITS[kind],
        window_minutes=int(settings.get("minutes", 0)),
        streak_start=start,
    )


def _observed(
    kind: str,
    rows: list[Mapping[str, Any]],
    settings: Mapping[str, Any],
    points: Sequence[Mapping[str, Any]],
    stopped_enabled: bool,
) -> tuple[float, float] | None:
    """(observed, threshold) of the window, or None when it does not fire."""
    if kind == "latency":
        calls = number(rows, "request_count")
        # Never an alert with a sample below the floor: not with 3 slow calls.
        if calls >= settings["min_requests"] and all(
            _value(row, "latency_p95_ms") > settings["p95_ms"] for row in rows
        ):
            return max(_value(row, "latency_p95_ms") for row in rows), settings["p95_ms"]
        return None
    if kind == "errors":
        calls = number(rows, "request_count")
        if calls >= settings["min_requests"]:
            pct = rate(rows)
            if pct > settings["threshold_pct"]:
                return pct, settings["threshold_pct"]
        return None
    if kind == "timeout":
        total = number(rows, "timeout_count")
        if total >= settings["count"]:
            return total, settings["count"]
        return None
    if kind == "stopped":
        if not stopped_enabled:
            return None
        # The service had calls in the 7 days before, and none in the window: no row, or rows
        # with only zeros. The window sum alone never says it stopped.
        had_calls = any(
            row.get("source") == "monitoring" and _value(row, "request_count") > 0 for row in points
        )
        if had_calls and number(rows, "request_count") == 0:
            return 0.0, settings["minutes"]
        return None
    if kind == "volume":
        total = number(rows, "request_count")
        low, high = settings.get("min_requests"), settings.get("max_requests")
        if low is not None and high is not None and low >= high:
            return None
        if high is not None and total > high:
            return total, high
        if low is not None and 0 < total < low:
            return total, low
        return None
    if kind == "backlog":
        aged = [row for row in rows if row.get("oldest_unacked_seconds") is not None]
        latest = max((_value(row, "oldest_unacked_seconds") for row in aged), default=0.0)
        if latest > settings["oldest_unacked_seconds"]:
            return latest, settings["oldest_unacked_seconds"]
        return None
    return None


# The streak looks back at most 6 h (the incident's first breach can be older than the window).
STREAK_LOOKBACK = timedelta(hours=6)


def _streak(
    found: Mapping[str, Mapping[str, Any]],
    kind: str,
    settings: Mapping[str, Any],
    until: datetime,
    seconds: int,
) -> str | None:
    """The `bucket_start` of the first bucket of the continuous violating run that reaches
    the watermark, looked back at most 6 h. A bucket without a row (or without a violation)
    ends the run. None when no bucket of the run violates."""
    step = timedelta(seconds=seconds)
    count = math.ceil(STREAK_LOOKBACK.total_seconds() / seconds)
    run: datetime | None = None
    for k in range(count, 0, -1):
        row = found.get((until - k * step).isoformat(), {})
        if STREAKS[kind](row, settings):
            if run is None:
                run = until - k * step
        else:
            run = None
    return run.isoformat() if run is not None else None


BASE: dict[str, Severity] = {
    "errors": "high",
    "stopped": "high",
    "timeout": "medium",
    "latency": "medium",
    "volume": "medium",
    "backlog": "medium",
}

# The magnitude thresholds of section 5, named so the proposal can be calibrated in one place.
ERROR_CRITICAL_RATE = 25.0
ERROR_CRITICAL_CALLS = 50
STOPPED_CRITICAL_MULTIPLE = 4
TIMEOUT_HIGH_COUNT = 10
LATENCY_HIGH_MULTIPLE = 3
VOLUME_HIGH_MULTIPLE = 3
VOLUME_LOW_MULTIPLE = 3
BACKLOG_HIGH_MULTIPLE = 3
BACKLOG_CRITICAL_MULTIPLE = 12


# The member's decision of 2026-12-18 (option B): outside `prd` the level of a signal
# incident is capped at `medium`, so under the default `incident` rule (alerts from `high`
# up) a signal incident only alerts in production. It still opens and shows on the
# screens, and outside `prd` there is never a `critical`: quiet hours are never pierced
# and no automatic AI diagnosis is requested there.
NON_PRODUCTION_CEILING: Severity = "medium"


def severity(
    kind: str,
    observed: float,
    threshold: float,
    environment: str,
    previous: str | None = None,
    sample: int = 0,
    *,  # The lower limit of `volume`, which the spec signature has no room for; see the PR.
    low_limit: float | None = None,
) -> Severity:
    """The severity of a signal incident (section 5: the member's decision of 2026-12-18).

    Only rises automatically, and a manual downgrade is never undone. In `prd` the level
    climbs one step, capped at `high`: `critical` comes only from the magnitude, never from
    "is production", because critical pierces the quiet hours and asks for an AI diagnosis.
    Outside `prd` (any environment that is not `prd`, not only dev and hml) the level is
    capped at `NON_PRODUCTION_CEILING` after the magnitude logic and before `previous` is
    applied, so an open incident is never downgraded by the cap. For `stopped`, `observed`
    is how long the service has been stopped, counted by the caller from the streak start
    (the last bucket with calls).
    """
    base = SEVERITIES.index(BASE[kind])
    level = base
    multiple = {"latency": LATENCY_HIGH_MULTIPLE, "backlog": BACKLOG_HIGH_MULTIPLE}.get(kind)
    if multiple and observed >= multiple * threshold:
        level = max(level, SEVERITIES.index("high"))
    if kind == "timeout" and observed >= TIMEOUT_HIGH_COUNT:
        level = max(level, SEVERITIES.index("high"))
    if kind == "volume":
        high_side = observed >= VOLUME_HIGH_MULTIPLE * threshold
        low_side = low_limit is not None and 0 < observed <= low_limit / VOLUME_LOW_MULTIPLE
        if high_side or low_side:
            level = max(level, SEVERITIES.index("high"))
    if kind == "errors" and observed >= ERROR_CRITICAL_RATE and sample >= ERROR_CRITICAL_CALLS:
        level = SEVERITIES.index("critical")
    if kind == "stopped" and observed >= STOPPED_CRITICAL_MULTIPLE * threshold:
        level = SEVERITIES.index("critical")
    if kind == "backlog" and observed >= BACKLOG_CRITICAL_MULTIPLE * threshold:
        level = SEVERITIES.index("critical")
    if environment == "prd" and level < SEVERITIES.index("high"):
        # One level up in production, capped at high; a magnitude critical stays critical.
        level += 1
    elif environment != "prd" and level > SEVERITIES.index(NON_PRODUCTION_CEILING):
        # Option B (2026-12-18): outside `prd` even a magnitude critical or high stays at
        # the ceiling. Applied before `previous`, so an open incident is never downgraded.
        level = SEVERITIES.index(NON_PRODUCTION_CEILING)
    if previous is not None and previous in SEVERITIES:
        level = max(level, SEVERITIES.index(previous))
    return SEVERITIES[level]
