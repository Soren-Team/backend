"""Google Cloud Monitoring connector (provider `gcp_monitoring`), starting with Cloud Run.

Reads `projects.timeSeries.list` (GET .../v3/projects/{id}/timeSeries) with aggregation (the
official `Aggregation` reference): `ALIGN_DELTA` + `REDUCE_SUM` for the count per response
code, and `ALIGN_PERCENTILE_50/95` per series + `REDUCE_MAX` between series (revisions) for
the latency — the maximum between revisions is a conservative upper bound of the service
percentile, which the guide documents.

A metric takes up to 120 s to become visible: the read goes up to now-5 min and only closed
windows are delivered. The Checkpoint is the end of the last delivered window; when resuming,
the last two windows are reread (the `soren.service_metrics` upsert absorbs the repetition).
The same JSON key as the logs connector is used with the `monitoring.read` scope, and the
user pastes the credential again into the second connector (decision recorded in the spec).

Quota and price: the Monitoring read quota value is not in the documentation (Google says to
check the console), and the read price is unconfirmed — hence conservative, configurable
defaults (30 req/min, a ceiling of 60 calls per Sync).
Not tested against real GCP.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import httpx

from soren_connectors.base import (
    Batch,
    Checkpoint,
    ConfigErrors,
    ConnectorError,
    RateLimitPolicy,
    Secret,
    TestResult,
)
from soren_connectors.gcp.auth import MONITORING_SCOPE, Endpoints, access_token, principal
from soren_connectors.gcp.connector import PROJECT, SERVICE, rfc3339

METRIC_DELAY = timedelta(minutes=5)
BACKFILL_SPAN = timedelta(hours=6)
REQUEST_COUNT = "run.googleapis.com/request_count"
REQUEST_LATENCIES = "run.googleapis.com/request_latencies"
PERMISSION = "monitoring.timeSeries.list"
ROLE = "roles/monitoring.viewer"
# One page in the preview path is enough: the assistant cannot spend the customer's quota
# counting everything.
PAGE_SIZE = 100000
BUCKET_SECONDS = (60, 300, 900)


def bucket_floor(moment: datetime, seconds: int) -> datetime:
    """Epoch-aligned to the bucket multiples: the window boundaries stay stable across reads."""
    epoch = int(moment.timestamp())
    return datetime.fromtimestamp(epoch - epoch % seconds, tz=UTC)


def service_names_filter(services: list[str]) -> str:
    return " OR ".join(f'"{name}"' for name in services)


def denial(response: httpx.Response, project: str, account: str) -> str:
    """The reason for the 403: the API is disabled, or the Service Account lacks the role."""
    try:
        error = response.json().get("error", {})
    except ValueError:
        error = {}
    details = error.get("details", []) if isinstance(error, dict) else []
    reasons = {str(item.get("reason")) for item in details if isinstance(item, dict)}
    text = str(error.get("message", "")) if isinstance(error, dict) else ""
    if "SERVICE_DISABLED" in reasons or "has not been used" in text or "is disabled" in text:
        return (
            f"The Cloud Monitoring API is disabled in project {project}: "
            "enable it in the Google Cloud console."
        )
    return (
        f"The Service Account {account} lacks the {PERMISSION} permission "
        f"in project {project}: grant the {ROLE} role."
    )


class GcpMonitoringConnector:
    provider: ClassVar[str] = "gcp_monitoring"
    # The Monitoring read quota value is unconfirmed: conservative default (the spec asks 30).
    rate_limit: ClassVar[RateLimitPolicy] = RateLimitPolicy(requests_per_minute=30)

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        endpoints: Endpoints | None = None,
    ) -> None:
        self.transport = transport
        self.endpoints = endpoints or Endpoints.from_environment()
        self.clock = clock
        self.sleep = sleep
        # Reused between the retries of the runtime in the same Sync.
        self.token: tuple[str, float] | None = None
        self.last_request: float | None = None

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport, timeout=httpx.Timeout(30.0))

    def validate_config(self, config: Mapping[str, Any]) -> ConfigErrors:
        errors: ConfigErrors = {}
        if not PROJECT.match(str(config.get("project_id", ""))):
            errors["project_id"] = "GCP project id"
        if config.get("auth", "key") != "key":
            errors["auth"] = "key (the keyless mode is not available yet)"
        services = config.get("services", [])
        if (
            not isinstance(services, list)
            or len(services) > 200
            or not all(SERVICE.match(str(s)) for s in services)
        ):
            errors["services"] = "list of Cloud Run service names, up to 200"
        if config.get("bucket_seconds", 300) not in BUCKET_SECONDS:
            errors["bucket_seconds"] = "60, 300 or 900"
        if config.get("backfill_hours", 24) not in (24, 168):
            errors["backfill_hours"] = "24 or 168"
        rpm = config.get("requests_per_minute", 30)
        if not isinstance(rpm, int) or not 1 <= rpm <= 600:
            errors["requests_per_minute"] = "from 1 to 600"
        ceiling = config.get("max_api_calls", 60)
        if not isinstance(ceiling, int) or not 1 <= ceiling <= 10000:
            errors["max_api_calls"] = "from 1 to 10000"
        return errors

    async def bearer(self, client: httpx.AsyncClient, secret: Secret) -> str:
        if self.token is None or self.token[1] < time.monotonic() + 60:
            token, seconds = await access_token(
                client, secret, self.endpoints.oauth, MONITORING_SCOPE
            )
            self.token = (token, time.monotonic() + seconds)
        return self.token[0]

    async def pace(self, config: Mapping[str, Any]) -> None:
        """Spaces the calls by the configured rate, also across retries of the same Sync."""
        interval = 60.0 / int(config.get("requests_per_minute", 30))
        if self.last_request is not None:
            wait = interval - (time.monotonic() - self.last_request)
            if wait > 0:
                await self.sleep(round(wait, 1))
        self.last_request = time.monotonic()

    async def read_time_series(
        self,
        client: httpx.AsyncClient,
        secret: Secret,
        config: Mapping[str, Any],
        params: dict[str, str],
    ) -> Mapping[str, Any]:
        token = await self.bearer(client, secret)
        await self.pace(config)
        url = f"{self.endpoints.monitoring}/projects/{config['project_id']}/timeSeries"
        try:
            response = await client.get(
                url, params=params, headers={"authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError as exc:
            raise ConnectorError("transient", "Cloud Monitoring did not respond.") from exc
        if response.status_code == 200:
            try:
                found = response.json()
            except ValueError as exc:
                raise ConnectorError("transient", "Unexpected Cloud Monitoring response.") from exc
            return found if isinstance(found, dict) else {}
        if response.status_code == 429:
            raise ConnectorError("rate_limit", "The Cloud Monitoring read quota is exhausted.", 60)
        if response.status_code == 401:
            raise ConnectorError("auth", "Google rejected the credential.")
        if response.status_code == 403:
            raise ConnectorError(
                "auth", denial(response, str(config["project_id"]), principal(secret))
            )
        if response.status_code in (400, 404):
            raise ConnectorError("invalid", "Invalid project or Monitoring query.")
        raise ConnectorError("transient", f"Cloud Monitoring answered HTTP {response.status_code}.")

    def count_params(
        self, config: Mapping[str, Any], start: datetime, until: datetime
    ) -> dict[str, str]:
        """The request-count query of one span: DELTA aligned, summed between series, grouped
        by service and response code."""
        parts = [f'metric.type="{REQUEST_COUNT}"']
        services = config.get("services") or []
        if services:
            parts.append(f"resource.label.service_name=({service_names_filter(services)})")
        return {
            "filter": " AND ".join(parts),
            "interval.startTime": rfc3339(start),
            "interval.endTime": rfc3339(until),
            "aggregation.alignmentPeriod": f"{int(config.get('bucket_seconds', 300))}s",
            "aggregation.perSeriesAligner": "ALIGN_DELTA",
            "aggregation.crossSeriesReducer": "REDUCE_SUM",
            "aggregation.groupByFields": "resource.label.service_name,metric.label.response_code",
            "view": "FULL",
            "pageSize": str(PAGE_SIZE),
        }

    def latency_params(
        self, config: Mapping[str, Any], start: datetime, until: datetime, aligner: str
    ) -> dict[str, str]:
        """p50 or p95 per series (revision), reduced with the maximum between series: a
        conservative upper bound of the service percentile (registered in the guide)."""
        return {
            "filter": f'metric.type="{REQUEST_LATENCIES}"',
            "interval.startTime": rfc3339(start),
            "interval.endTime": rfc3339(until),
            "aggregation.alignmentPeriod": f"{int(config.get('bucket_seconds', 300))}s",
            "aggregation.perSeriesAligner": aligner,
            "aggregation.crossSeriesReducer": "REDUCE_MAX",
            "aggregation.groupByFields": "resource.label.service_name",
            "view": "FULL",
            "pageSize": str(PAGE_SIZE),
        }

    async def read_span(
        self,
        client: httpx.AsyncClient,
        secret: Secret,
        config: Mapping[str, Any],
        start: datetime,
        until: datetime,
        state: dict[str, Any],
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """The metric points of one span, keyed by (service, bucket start). Three queries: the
        request count and the latencies at p50 and p95. Stops early when the call ceiling is
        reached (state["ceiling"]), instead of insisting."""
        bucket = int(config.get("bucket_seconds", 300))
        points: dict[tuple[str, str], dict[str, Any]] = {}
        queries: list[tuple[dict[str, str], str]] = [
            (self.count_params(config, start, until), "count"),
            (self.latency_params(config, start, until, "ALIGN_PERCENTILE_50"), "p50"),
            (self.latency_params(config, start, until, "ALIGN_PERCENTILE_95"), "p95"),
        ]
        for params, kind in queries:
            page_token: str | None = None
            while True:
                if state["calls"] >= int(config.get("max_api_calls", 60)):
                    state["ceiling"] = True
                    return points
                page = dict(params)
                if page_token:
                    page["pageToken"] = page_token
                response = await self.read_time_series(client, secret, config, page)
                state["calls"] += 1
                for series in response.get("timeSeries") or []:
                    self.absorb(series, kind, bucket, points)
                page_token = response.get("nextPageToken")
                if not page_token:
                    break
        return points

    def absorb(
        self,
        series: Mapping[str, Any],
        kind: str,
        bucket: int,
        points: dict[tuple[str, str], dict[str, Any]],
    ) -> None:
        """One returned time series into the points dict. The service name comes from the
        resource label; an invalid name is discarded."""
        name = (series.get("resource") or {}).get("labels", {}).get("service_name")
        if not isinstance(name, str) or not SERVICE.match(name):
            return
        for point in series.get("points") or []:
            interval = point.get("interval") or {}
            end = interval.get("endTime")
            value = point.get("value") or {}
            if not isinstance(end, str):
                continue
            try:
                moment = datetime.fromisoformat(end.replace("Z", "+00:00"))
            except ValueError:
                continue
            key = (name, rfc3339(moment - timedelta(seconds=bucket)))
            entry = points.setdefault(
                key,
                {
                    "app_type": "cloud_run",
                    "service": name,
                    "bucket_start": key[1],
                    "bucket_seconds": bucket,
                    "source": "monitoring",
                },
            )
            if kind == "count":
                code = str(
                    (series.get("metric") or {}).get("labels", {}).get("response_code") or ""
                )
                try:
                    raw = value.get("int64Value")
                    if not isinstance(raw, str | int):
                        continue
                    amount = int(raw)
                except (TypeError, ValueError):
                    continue
                entry["request_count"] = entry.get("request_count", 0) + amount
                if code.startswith("5"):
                    entry["error_count"] = entry.get("error_count", 0) + amount
                if code == "504":
                    entry["timeout_count"] = entry.get("timeout_count", 0) + amount
            else:
                try:
                    raw = value.get("doubleValue")
                    if not isinstance(raw, str | int | float):
                        continue
                    latency = float(raw)
                except (TypeError, ValueError):
                    continue
                entry[f"latency_{kind}_ms"] = max(entry.get(f"latency_{kind}_ms", 0.0), latency)

    async def test_connection(
        self, secret: Secret, config: Mapping[str, Any], *, preview: bool = False
    ) -> TestResult:
        """A small query of the last hour proving the permission; with `preview`, how many
        Cloud Run services had metrics in that hour."""
        try:
            async with self.client() as client:
                now = self.clock()
                start = now - timedelta(hours=1)
                until = now - METRIC_DELAY
                if not preview:
                    params = self.count_params(config, start, until)
                    params["pageSize"] = "1"
                    await self.read_time_series(client, secret, config, params)
                    return TestResult(
                        True,
                        "Connection established: the Service Account reads the project's metrics.",
                    )
                state: dict[str, Any] = {"calls": 0, "ceiling": False}
                points = await self.read_span(client, secret, config, start, until, state)
        except ConnectorError as exc:
            return TestResult(False, exc.message)
        found = len({service for service, _ in points})
        return TestResult(
            True,
            f"Connection established. {found} Cloud Run services with metrics in the last hour.",
        )

    async def collect(
        self, secret: Secret, config: Mapping[str, Any], checkpoint: Checkpoint | None
    ) -> AsyncIterator[Batch]:
        bucket = int(config.get("bucket_seconds", 300))
        now = self.clock()
        latest = bucket_floor(now - METRIC_DELAY, bucket)
        if checkpoint and checkpoint.get("until"):
            # Reread the last two windows: the upsert absorbs the repetition. Nothing to
            # deliver when no window closed since the Checkpoint (a batch ending at it would
            # look like a broken pagination cursor).
            previous = datetime.fromisoformat(str(checkpoint["until"]).replace("Z", "+00:00"))
            if previous >= latest:
                return
            start = previous - 2 * timedelta(seconds=bucket)
        else:
            start = bucket_floor(
                now - timedelta(hours=int(config.get("backfill_hours", 24))), bucket
            )
        state: dict[str, Any] = {"calls": 0, "ceiling": False}
        async with self.client() as client:
            while start < latest:
                span_end = min(start + BACKFILL_SPAN, latest)
                points = await self.read_span(client, secret, config, start, span_end, state)
                meta: dict[str, Any] = {"api_calls": state["calls"]}
                if state["ceiling"]:
                    meta["calls_ceiling_reached"] = True
                yield Batch(
                    [],
                    {"until": rfc3339(span_end)},
                    meta=meta,
                    points=sorted(points.values(), key=lambda p: (p["service"], p["bucket_start"])),
                )
                if state["ceiling"]:
                    # Interrupted with a warning instead of insisting: the next Sync resumes
                    # from the Checkpoint.
                    return
                start = span_end
