"""Validation of the metric points before `store_batch` writes them to
`soren.service_metrics` (delivery 4). Pure tests, no database. Not tested against real GCP."""

from typing import Any

import pytest
from soren_connector_worker.sync import valid_point, valid_points

POINT = {
    "app_type": "cloud_run",
    "service": "orders-sync",
    "bucket_start": "2026-12-17T14:00:00+00:00",
    "bucket_seconds": 300,
    "source": "monitoring",
    "request_count": 120,
    "error_count": 3,
    "timeout_count": 1,
    "latency_p50_ms": 12.5,
    "latency_p95_ms": 480.0,
}


def test_a_valid_point_goes_through() -> None:
    assert valid_point(POINT) == POINT


def test_worker_filled_columns_are_tolerated_and_ignored() -> None:
    # tenant_id and friends are filled by the worker from the connector row, never from the
    # point; their presence is tolerated and does not reach the upsert.
    assert valid_point({**POINT, "tenant_id": "x", "integration_id": "y"}) == POINT


@pytest.mark.parametrize(
    "change",
    [
        {"app_type": "run"},
        {"source": "logs"},
        {"service": "Orders-Sync"},
        {"service": ""},
        {"service": "a" * 64},
        {"service": 7},
        {"bucket_seconds": 120},
        {"bucket_seconds": "300"},
        {"bucket_seconds": True},
        {"bucket_start": "2026-12-17T14:00:00"},
        {"bucket_start": "ontem"},
        {"extra": 1},
        {"request_count": -1},
        {"request_count": "120"},
        {"request_count": True},
        {"latency_p95_ms": -0.5},
    ],
)
def test_an_invalid_point_is_discarded(change: dict[str, Any]) -> None:
    assert valid_point({**POINT, **change}) is None


def test_metric_columns_are_optional() -> None:
    point = {
        "app_type": "pubsub",
        "service": "sub-1",
        "bucket_start": "2026-12-17T14:00:00+00:00",
        "bucket_seconds": 60,
        "source": "monitoring",
        "undelivered_messages": 0,
        "oldest_unacked_seconds": 42.5,
    }
    assert valid_point(point) == point


def test_a_point_that_is_not_a_dict_is_discarded() -> None:
    assert valid_point("cloud_run") is None


def test_valid_points_returns_the_valid_ones_and_the_discarded_count() -> None:
    good = dict(POINT)
    keep, discarded = valid_points([good, {"app_type": "x"}, "nope"])  # type: ignore[list-item]
    assert keep == [good]
    assert discarded == 2
