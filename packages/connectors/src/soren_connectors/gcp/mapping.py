"""Entrada do Cloud Logging (`LogEntry`) → Evento no Contrato v1 (sem `integration_id`)."""

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from soren_connectors.base import stable_uuid7
from soren_connectors.common import STATUS_CATEGORIES
from soren_connectors.gcp.app_types import SERVICE_LABELS

SEVERITIES = {
    "DEFAULT": "INFO",
    "DEBUG": "DEBUG",
    "INFO": "INFO",
    "NOTICE": "INFO",
    "WARNING": "WARNING",
    "ERROR": "ERROR",
    "CRITICAL": "CRITICAL",
    "ALERT": "CRITICAL",
    "EMERGENCY": "CRITICAL",
}
MESSAGE_CATEGORIES = [
    ("TIMEOUT", re.compile(r"(?i)time[d ]?\s?out|deadline exceeded")),
    ("RATE_LIMIT", re.compile(r"(?i)too many requests|rate limit|quota")),
    ("AUTH", re.compile(r"(?i)unauthori[sz]ed|forbidden|permission denied")),
    ("CONNECTIVITY", re.compile(r"(?i)connection (refused|reset)|unreachable")),
]
NANOS = re.compile(r"(\.\d{6})\d+")
ATTRIBUTE = re.compile(r"[^a-z0-9_]+")
# A Google duration (`httpRequest.latency`) is a string like "12.345678901s": seconds with up
# to 9 fractional digits and a trailing "s".
DURATION = re.compile(r"^-?\d+(?:\.\d+)?s$")
# Log `resource.type` -> event `app_type`. Cloud Functions gen 2 runs on Cloud Run and shows up
# in the logs as `cloud_run_revision`; telling the generations apart is out of scope here.
APP_TYPES = {
    "cloud_run_revision": "cloud_run",
    "cloud_function": "cloud_functions",
    "k8s_container": "gke",
    "pubsub_subscription": "pubsub",
    "pubsub_topic": "pubsub",
}


def origin_id(entry: Mapping[str, Any]) -> str:
    """insertId, ou o hash da entrada quando ele falta: duas entradas diferentes no mesmo
    instante não podem virar o mesmo event_id."""
    if entry.get("insertId"):
        return str(entry["insertId"])
    canonical = json.dumps(entry, sort_keys=True, ensure_ascii=False, default=str)
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def timestamp(value: str) -> datetime:
    """O Logging usa nanossegundos; o contrato aceita até microssegundos."""
    return datetime.fromisoformat(NANOS.sub(r"\1", value).replace("Z", "+00:00"))


def category(status: int | None, message: str | None) -> str:
    if status in STATUS_CATEGORIES:
        return STATUS_CATEGORIES[status]
    for name, pattern in MESSAGE_CATEGORIES:
        if message and pattern.search(message):
            return name
    return "UNKNOWN"


def attribute_name(key: str) -> str | None:
    name = ATTRIBUTE.sub("_", key.lower()).strip("_")[:40]
    return name if name and name[0].isalpha() else None


def duration_ms(value: Any) -> int | None:
    """`httpRequest.latency` (a Google duration like "12.345678901s") rounded to the nearest
    millisecond. Absent, invalid or negative: None, and the attribute is omitted."""
    if not isinstance(value, str) or not DURATION.match(value):
        return None
    seconds = float(value[:-1])
    if seconds < 0:
        return None
    return round(seconds * 1000)


def app_type(resource_type: Any) -> str | None:
    """The app type from the log `resource.type`: a mapped table value, `apigee` for any
    `apigee.googleapis.com/...` resource, `other` for anything else, and None when the entry
    has no resource type at all."""
    if not isinstance(resource_type, str) or not resource_type:
        return None
    if resource_type.startswith("apigee.googleapis.com/"):
        return "apigee"
    return APP_TYPES.get(resource_type, "other")


def attributes(
    *sources: Mapping[str, Any], keep: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Flat attributes out of the sources. `keep` is written first and wins: a payload key with
    the same name never overrides it, and the 64-attribute ceiling still holds for the total."""
    flat: dict[str, Any] = dict(keep or {})
    for source in sources:
        for key, value in source.items():
            name = attribute_name(str(key))
            if name is None or name in flat or len(flat) >= 64:
                continue
            if isinstance(value, bool | int | float) or value is None:
                flat[name] = value
            elif isinstance(value, str):
                flat[name] = value[:200]
    return flat


def to_event(entry: Mapping[str, Any]) -> dict[str, Any]:
    payload: Mapping[str, Any] = entry.get("jsonPayload") or {}
    labels: Mapping[str, Any] = entry.get("labels") or {}
    resource: Mapping[str, Any] = entry.get("resource") or {}
    resource_labels: Mapping[str, Any] = resource.get("labels") or {}
    http: Mapping[str, Any] = entry.get("httpRequest") or {}
    moment = timestamp(str(entry["timestamp"]))
    severity = SEVERITIES.get(str(entry.get("severity", "DEFAULT")), "INFO")
    raw_message = payload.get("message") or entry.get("textPayload")
    # `message` pode vir como objeto ou número no jsonPayload.
    message = (
        None
        if raw_message is None
        else raw_message
        if isinstance(raw_message, str)
        else json.dumps(raw_message, ensure_ascii=False)
    )
    status = http.get("status")
    status = int(status) if isinstance(status, int | str) and str(status).isdigit() else None
    # The service name comes from the label of the resource type (RF08): each app type names
    # its service differently. Types without a label keep the old fallback.
    type_name = resource.get("type")
    service_label = (
        SERVICE_LABELS.get(type_name, "service_name")
        if isinstance(type_name, str)
        else "service_name"
    )

    event: dict[str, Any] = {
        "schema_version": "1.0",
        "event_id": stable_uuid7(f"gcp:{origin_id(entry)}:{entry['timestamp']}", moment),
        "timestamp": moment.isoformat(),
        "source": {
            "provider": "gcp",
            "service": str(resource_labels.get(service_label) or type_name or "logging")[:128],
            "resource": str(type_name or "global")[:256],
        },
        "operation": str(
            payload.get("operation")
            or labels.get("operation")
            or http.get("requestMethod")
            or str(entry.get("logName", "")).rsplit("/", 1)[-1]
            or "desconhecida"
        )[:128],
        "severity": severity,
    }
    trace = entry.get("trace")
    if trace:
        event["trace_id"] = str(trace).rsplit("/", 1)[-1][:256]
    execution = labels.get("execution_id") or payload.get("execution_id")
    if execution:
        event["execution_id"] = str(execution)[:256]
    if severity in {"ERROR", "CRITICAL"} or (status is not None and status >= 400):
        error: dict[str, Any] = {"category": category(status, message)}
        if status is not None and 100 <= status <= 599:
            error["http_status"] = status
        if message:
            error["message"] = str(message)[:8192]
        event["error"] = error
    used = {"message", "operation", "execution_id"}
    # Derived attributes first: they describe where the entry came from, so a payload field
    # with the same name cannot shadow them.
    keep: dict[str, Any] = {}
    kind = app_type(resource.get("type"))
    if kind is not None:
        keep["app_type"] = kind
    latency = duration_ms(http.get("latency"))
    if latency is not None:
        keep["duration_ms"] = latency
    extra = attributes({k: v for k, v in payload.items() if k not in used}, labels, keep=keep)
    extra.pop("execution_id", None)
    if extra:
        event["attributes"] = extra
    return event
