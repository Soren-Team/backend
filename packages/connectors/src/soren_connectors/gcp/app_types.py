"""The five GCP app types as typed data: where their logs live, which service label names the
service, which metrics exist, how late the metrics land, and which signals the product can
detect from each source (delivery 3 of the "GCP + latency" phase).

"yes" means the data is available at the source, not that a rule exists yet: the rules are
delivery 6. Facts read from the official Google reference on 2026-12-17
(`monitoring/api/metrics_gcp*`, `logging/docs/api/v2/resource-list`) are marked "(doc)" in the
guide (`docs/guia/gcp-app-types.md`); everything this module flags as unconfirmed stays marked.
Not tested against real GCP.
"""

from dataclasses import dataclass
from typing import Final

# Detection levels of a signal: "yes" (available at the source), "partial" (available with
# limits), "no" (not available), "n/a" (the signal does not apply to this kind of app).
LEVELS: Final = ("yes", "partial", "no", "n/a")
SIGNALS: Final = ("error", "volume", "silence", "latency", "timeout", "queue_delay")


@dataclass(frozen=True)
class Metric:
    """A Cloud Monitoring metric of the app type, as the reference documents it."""

    name: str
    kind: str  # DELTA, GAUGE
    value_type: str  # INT64, DOUBLE, DISTRIBUTION
    unit: str  # "1", "ms", "s", "ns"
    labels: tuple[str, ...] = ()
    # The metric is BETA or ALPHA at Google: it can change without notice.
    beta: bool = False


@dataclass(frozen=True)
class Detection:
    level: str
    reason: str


@dataclass(frozen=True)
class LogTarget:
    """One log resource type of the app and the label that names the service. `label` is None
    when the logs have no per-service resource (marked as unconfirmed for Apigee)."""

    resource_type: str
    label: str | None


@dataclass(frozen=True)
class AppType:
    key: str
    log_targets: tuple[LogTarget, ...]
    metrics: tuple[Metric, ...]
    # How late a metric point can take to become visible in Cloud Monitoring.
    metric_delay_seconds: int | None
    detection: dict[str, Detection]
    # What this module could not confirm against the official reference: treat as open.
    unconfirmed: tuple[str, ...] = ()


@dataclass(frozen=True)
class Retention:
    """How long Cloud Monitoring keeps the metrics in full resolution (limits the history a
    newly connected Soren can read back)."""

    text: str


CLOUD_RUN_METRICS: Final = (
    Metric(
        name="run.googleapis.com/request_count",
        kind="DELTA",
        value_type="INT64",
        unit="1",
        labels=("response_code", "response_code_class"),
    ),
    Metric(
        name="run.googleapis.com/request_latencies",
        kind="DELTA",
        value_type="DISTRIBUTION",
        unit="ms",
    ),
)
FUNCTIONS_METRICS: Final = (
    Metric(
        name="cloudfunctions.googleapis.com/function/execution_count",
        kind="DELTA",
        value_type="INT64",
        unit="1",
        labels=("status",),
    ),
    Metric(
        name="cloudfunctions.googleapis.com/function/execution_times",
        kind="DELTA",
        value_type="DISTRIBUTION",
        unit="ns",
    ),
)
APIGEE_METRICS: Final = (
    Metric(
        name="apigee.googleapis.com/proxy/request_count",
        kind="DELTA",
        value_type="INT64",
        unit="1",
        labels=("response_code", "fault_code", "fault_source"),
        beta=True,
    ),
    Metric(
        name="apigee.googleapis.com/proxy/response_count",
        kind="DELTA",
        value_type="INT64",
        unit="1",
        labels=("response_code", "fault_code", "fault_source"),
        beta=True,
    ),
    Metric(
        name="apigee.googleapis.com/proxy/latencies",
        kind="DELTA",
        value_type="DISTRIBUTION",
        unit="ms",
        beta=True,
    ),
)
PUBSUB_METRICS: Final = (
    Metric(
        name="pubsub.googleapis.com/subscription/oldest_unacked_message_age",
        kind="GAUGE",
        value_type="INT64",
        unit="s",
    ),
    Metric(
        name="pubsub.googleapis.com/subscription/num_undelivered_messages",
        kind="GAUGE",
        value_type="INT64",
        unit="1",
    ),
    Metric(
        name="pubsub.googleapis.com/subscription/push_request_latencies",
        kind="DELTA",
        value_type="DISTRIBUTION",
        unit="s",
    ),
)

DETECTION: Final = {
    "cloud_run": {
        "error": Detection("yes", "request_count by response_code and error logs"),
        "volume": Detection("yes", "request_count"),
        "silence": Detection("yes", "request_count stops"),
        "latency": Detection("yes", "request_latencies (p50/p95)"),
        "timeout": Detection("yes", "response_code 504"),
        "queue_delay": Detection("n/a", "not applicable: request-based app"),
    },
    # Functions gen 2 runs on Cloud Run and is seen as cloud_run (same logs and metrics).
    # This entry is Functions gen 1.
    "cloud_functions": {
        "error": Detection("yes", "execution_count by status (error, crash, out of memory)"),
        "volume": Detection("yes", "execution_count"),
        "silence": Detection("yes", "execution_count stops"),
        "latency": Detection("yes", "execution_times"),
        "timeout": Detection("yes", "status=timeout"),
        "queue_delay": Detection("n/a", "not applicable: request-based app"),
    },
    "gke": {
        "error": Detection("yes", "container logs"),
        "volume": Detection("partial", "log volume only, no request metric per app"),
        "silence": Detection("partial", "log absence only, which mixes app and producer"),
        "latency": Detection("no", "no native HTTP latency metric per app"),
        "timeout": Detection("partial", "from the log message text only"),
        "queue_delay": Detection("n/a", "not applicable: request-based app"),
    },
    "apigee": {
        "error": Detection("yes", "proxy/response_count by response_code and fault_code"),
        "volume": Detection("yes", "proxy/request_count"),
        "silence": Detection("yes", "proxy/request_count stops"),
        "latency": Detection("yes", "proxy/latencies"),
        "timeout": Detection("partial", "no dedicated timeout signal; from faults and codes"),
        "queue_delay": Detection("n/a", "not applicable: request-based app"),
    },
    "pubsub": {
        "error": Detection("partial", "delivery errors in the subscription logs"),
        "volume": Detection("partial", "num_undelivered_messages and log volume"),
        "silence": Detection("partial", "message age and undelivered count, not call silence"),
        "latency": Detection("no", "no call latency; push_request_latencies is push-only"),
        "timeout": Detection("no", "no request timeout concept"),
        "queue_delay": Detection("yes", "oldest_unacked_message_age and num_undelivered_messages"),
    },
}

APP_TYPES: Final[dict[str, AppType]] = {
    "cloud_run": AppType(
        key="cloud_run",
        log_targets=(LogTarget("cloud_run_revision", "service_name"),),
        metrics=CLOUD_RUN_METRICS,
        metric_delay_seconds=120,
        detection=DETECTION["cloud_run"],
    ),
    "cloud_functions": AppType(
        key="cloud_functions",
        log_targets=(LogTarget("cloud_function", "function_name"),),
        metrics=FUNCTIONS_METRICS,
        metric_delay_seconds=240,
        detection=DETECTION["cloud_functions"],
    ),
    "gke": AppType(
        key="gke",
        log_targets=(LogTarget("k8s_container", "container_name"),),
        metrics=(),
        metric_delay_seconds=None,
        detection=DETECTION["gke"],
        unconfirmed=(
            "the kubernetes.io metric list (monitoring/api/metrics_kubernetes)",
            "the metric publication delay",
        ),
    ),
    "apigee": AppType(
        key="apigee",
        log_targets=(
            LogTarget("apigee.googleapis.com/Environment", None),
            LogTarget("apigee.googleapis.com/Instance", None),
        ),
        metrics=APIGEE_METRICS,
        metric_delay_seconds=181,
        detection=DETECTION["apigee"],
        unconfirmed=(
            "a per-proxy log resource: the documented resources are Environment and Instance",
        ),
    ),
    "pubsub": AppType(
        key="pubsub",
        log_targets=(
            LogTarget("pubsub_subscription", "subscription_id"),
            LogTarget("pubsub_topic", "topic_id"),
        ),
        metrics=PUBSUB_METRICS,
        metric_delay_seconds=120,
        detection=DETECTION["pubsub"],
    ),
}

# Metric retention in Cloud Monitoring (RN06): limits the backfill a new connection can read.
METRIC_RETENTION: Final = Retention(
    "6 weeks in full resolution for the Cloud Run, Cloud Functions, Apigee and Pub/Sub"
    " metrics; 24 months for the kubernetes.io metrics"
)

# Log `resource.type` -> the resource label that names the service (RF08). Types not here fall
# back to the previous behavior (service_name, then the resource type).
SERVICE_LABELS: Final[dict[str, str]] = {
    target.resource_type: target.label
    for app in APP_TYPES.values()
    for target in app.log_targets
    if target.label is not None
}


def log_filter(app_type: str, names: list[str]) -> list[str]:
    """The Cloud Logging filter parts that select the app type's logs, optionally narrowed to
    the given service names. Pure data over APP_TYPES: the Cloud Run path of
    `GcpLoggingConnector.query()` uses it and must produce exactly the text it produced
    before. App types without a per-service label (Apigee, so far) filter by resource type
    only, until a delivery wires them to the configuration."""
    app = APP_TYPES.get(app_type)
    if app is None:
        raise ValueError(f"app type without a log filter: {app_type}")
    quoted = " OR ".join(f'"{name}"' for name in names)
    clauses = []
    for target in app.log_targets:
        parts = [f'resource.type="{target.resource_type}"']
        if target.label is not None and quoted:
            parts.append(f"resource.labels.{target.label}=({quoted})")
        clauses.append(" AND ".join(parts))
    if len(clauses) == 1:
        # Single target: plain parts, joined by AND by the caller (the historical shape).
        return clauses[0].split(" AND ")
    return ["(" + ") OR (".join(clauses) + ")"]
