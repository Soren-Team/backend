"""Delivery 3: the typed map of the five GCP app types, the Logging filter per type and the
service name taken from the type's label. Not tested against real GCP."""

from pathlib import Path

import pytest
from soren_connectors.gcp.app_types import (
    APP_TYPES,
    LEVELS,
    SERVICE_LABELS,
    SIGNALS,
    log_filter,
)
from soren_connectors.gcp.mapping import to_event

DOC = "docs/guia/gcp-app-types.md"


def test_the_five_types_are_in_the_map() -> None:
    assert set(APP_TYPES) == {"cloud_run", "cloud_functions", "gke", "apigee", "pubsub"}


def test_every_type_declares_all_signals_with_a_valid_level() -> None:
    for key, app in APP_TYPES.items():
        assert set(app.detection) == set(SIGNALS), key
        for signal, detection in app.detection.items():
            assert detection.level in LEVELS, (key, signal)
            assert detection.reason, (key, signal)


def test_every_resource_type_label_and_metric_appears_in_the_guide() -> None:
    # Wrapped table cells: compare against the doc with all whitespace collapsed.
    text = " ".join(Path(DOC).read_text(encoding="utf-8").split())
    for app in APP_TYPES.values():
        for target in app.log_targets:
            assert target.resource_type in text
            if target.label is not None:
                assert target.label in text
        for metric in app.metrics:
            assert metric.name in text
        delay = app.metric_delay_seconds
        if delay is not None:
            assert str(delay) in text


def test_functions_gen2_is_cloud_run_in_logs_and_metrics() -> None:
    # RN02: gen 2 shows up as cloud_run_revision; the map does not have a separate key.
    assert SERVICE_LABELS["cloud_run_revision"] == "service_name"
    assert "cloud_run" in APP_TYPES


def test_the_cloud_run_filter_is_exactly_the_previous_text() -> None:
    assert log_filter("cloud_run", ["orders-sync"]) == [
        'resource.type="cloud_run_revision"',
        'resource.labels.service_name=("orders-sync")',
    ]
    assert log_filter("cloud_run", ["a", "b"]) == [
        'resource.type="cloud_run_revision"',
        'resource.labels.service_name=("a" OR "b")',
    ]


def test_the_filter_of_types_with_several_resources() -> None:
    assert log_filter("pubsub", ["minha-sub"]) == [
        '(resource.type="pubsub_subscription" AND resource.labels.subscription_id=("minha-sub"))'
        ' OR (resource.type="pubsub_topic" AND resource.labels.topic_id=("minha-sub"))'
    ]


def test_apigee_has_no_per_service_filter() -> None:
    # No documented per-proxy log resource: the filter stays by resource type only.
    assert log_filter("apigee", ["checkout"]) == [
        '(resource.type="apigee.googleapis.com/Environment")'
        ' OR (resource.type="apigee.googleapis.com/Instance")'
    ]


def test_a_type_without_a_mapping_is_rejected() -> None:
    with pytest.raises(ValueError, match="app type"):
        log_filter("other", ["x"])


@pytest.mark.parametrize(
    ("resource_type", "label", "expected"),
    [
        (
            {"type": "cloud_run_revision", "labels": {"service_name": "orders"}},
            "service_name",
            "orders",
        ),
        (
            {"type": "cloud_function", "labels": {"function_name": "gera-nf"}},
            "function_name",
            "gera-nf",
        ),
        (
            {"type": "pubsub_subscription", "labels": {"subscription_id": "sub-1"}},
            "subscription_id",
            "sub-1",
        ),
        ({"type": "pubsub_topic", "labels": {"topic_id": "top-1"}}, "topic_id", "top-1"),
        ({"type": "k8s_container", "labels": {"container_name": "api"}}, "container_name", "api"),
    ],
)
def test_source_service_comes_from_the_type_label(
    resource_type: dict[str, object], label: str, expected: str
) -> None:
    event = to_event(
        {
            "insertId": "a1",
            "timestamp": "2026-11-02T14:05:00Z",
            "resource": resource_type,
        }
    )
    assert event["source"]["service"] == expected
    assert label in SERVICE_LABELS.values()


def test_a_type_without_a_mapped_label_keeps_the_old_behavior() -> None:
    event = to_event(
        {
            "insertId": "a1",
            "timestamp": "2026-11-02T14:05:00Z",
            "resource": {"type": "compute.googleapis.com/Instance", "labels": {"x": "1"}},
        }
    )
    assert event["source"]["service"] == "compute.googleapis.com/Instance"
