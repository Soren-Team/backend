"""The Google Cloud Monitoring connector (delivery 5), against fixtures in the official
`TimeSeries` documentation format. Fixtures are synthetic (see fixtures/gcp-monitoring/README).
Not tested against real GCP."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from soren_connectors.base import ConnectorError, Secret
from soren_connectors.gcp.auth import Endpoints
from soren_connectors.gcp.monitoring import GcpMonitoringConnector
from soren_connectors.testing import ConnectorContractTests

FIXTURES = Path(__file__).parent / "fixtures" / "gcp-monitoring"
NOW = datetime(2026, 12, 17, 14, 10, tzinfo=UTC)
CONFIG = {
    "project_id": "acme-integracoes",
    "auth": "key",
    "requests_per_minute": 600,
    "services": ["orders-sync"],
}


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


def service_account_key() -> str:
    """Test Service Account key, generated on the fly: never a real key in the repository."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return json.dumps(
        {
            "type": "service_account",
            "client_email": "soren-reader@acme-integracoes.iam.gserviceaccount.com",
            "private_key": pem,
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


KEY = service_account_key()

COUNT = "run.googleapis.com/request_count"


class Recorder:
    """Transport answering from the fixtures (one page per query), recording the requests."""

    def __init__(self, pages: dict[str, list[Any]] | None = None, status: int = 200) -> None:
        self.pages = pages or {
            COUNT: [fixture("timeseries-request-count.json")],
            "ALIGN_PERCENTILE_50": [fixture("timeseries-latencies-p50.json")],
            "ALIGN_PERCENTILE_95": [fixture("timeseries-latencies-p95.json")],
        }
        self.status = status
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "token-curto", "expires_in": 3600})
        params = dict(httpx.QueryParams(request.url.query))
        self.requests.append(params)
        if self.status != 200:
            name = "api-disabled.json" if self.status == 403 else "resource-exhausted.json"
            return httpx.Response(self.status, json=fixture(name))
        aligner = params.get("aggregation.perSeriesAligner", "")
        key = aligner if aligner.startswith("ALIGN_PERCENTILE") else COUNT
        series = self.pages.get(key) or []
        index = 1 if "pageToken" in params else 0
        return httpx.Response(200, json=series[index] if index < len(series) else {})


def connector(recorder: Recorder) -> GcpMonitoringConnector:
    return GcpMonitoringConnector(
        transport=httpx.MockTransport(recorder), clock=lambda: NOW, sleep=lambda _: asyncio.sleep(0)
    )


def collect(
    recorder: Recorder, config: dict[str, Any] | None = None, checkpoint: Any = None
) -> list[Any]:
    async def gather() -> list[Any]:
        return [
            batch
            async for batch in connector(recorder).collect(
                Secret(KEY), config or CONFIG, checkpoint
            )
        ]

    return asyncio.run(gather())


def points_of(recorder: Recorder, config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return [point for batch in collect(recorder, config) for point in batch.points]


def test_count_error_timeout_and_latency_per_window() -> None:
    points = points_of(Recorder())
    orders = {p["bucket_start"]: p for p in points if p["service"] == "orders-sync"}
    first = orders["2026-12-17T13:55:00Z"]
    assert first["app_type"] == "cloud_run"
    assert first["source"] == "monitoring"
    assert first["bucket_seconds"] == 300
    # request_count sums every response code; error counts 5xx; timeout counts 504.
    assert first["request_count"] == 102
    assert first["error_count"] == 2
    assert first["timeout_count"] == 2
    # p50/p95 take the maximum between the revision series.
    assert first["latency_p50_ms"] == 30.5
    assert first["latency_p95_ms"] == 480.0
    second = orders["2026-12-17T14:00:00Z"]
    assert second["request_count"] == 80
    # No 504 in this window: the column is simply absent.
    assert "timeout_count" not in second
    assert second["latency_p95_ms"] == 640.0
    billing = {p["bucket_start"]: p for p in points if p["service"] == "billing-api"}
    assert billing["2026-12-17T14:00:00Z"]["error_count"] == 1
    assert billing["2026-12-17T14:00:00Z"]["request_count"] == 1


def test_the_three_queries_of_each_window_carry_the_right_aggregation() -> None:
    recorder = Recorder()
    points_of(recorder, {**CONFIG, "bucket_seconds": 60})
    count, p50, p95 = recorder.requests[:3]
    assert count["filter"] == (
        'metric.type="run.googleapis.com/request_count"'
        ' AND resource.label.service_name=("orders-sync")'
    )
    assert count["aggregation.perSeriesAligner"] == "ALIGN_DELTA"
    assert count["aggregation.crossSeriesReducer"] == "REDUCE_SUM"
    assert "metric.label.response_code" in count["aggregation.groupByFields"]
    assert count["aggregation.alignmentPeriod"] == "60s"
    assert count["view"] == "FULL"
    assert p50["filter"] == 'metric.type="run.googleapis.com/request_latencies"'
    assert p50["aggregation.perSeriesAligner"] == "ALIGN_PERCENTILE_50"
    assert p50["aggregation.crossSeriesReducer"] == "REDUCE_MAX"
    assert p50["aggregation.groupByFields"] == "resource.label.service_name"
    assert p95["aggregation.perSeriesAligner"] == "ALIGN_PERCENTILE_95"


def test_filter_by_services_and_pagination() -> None:
    count = fixture("timeseries-request-count.json")
    count["nextPageToken"] = "pagina-2"
    pages = {
        COUNT: [count, {"timeSeries": []}],
        "ALIGN_PERCENTILE_50": [],
        "ALIGN_PERCENTILE_95": [],
    }
    recorder = Recorder(pages=pages)
    points_of(recorder)
    count_requests = [r for r in recorder.requests if "request_count" in r["filter"]]
    assert 'resource.label.service_name=("orders-sync")' in count_requests[0]["filter"]
    assert count_requests[1]["pageToken"] == "pagina-2"


def test_an_empty_response_produces_no_points() -> None:
    recorder = Recorder(pages={COUNT: [], "ALIGN_PERCENTILE_50": [], "ALIGN_PERCENTILE_95": []})
    assert points_of(recorder) == []


def test_an_invalid_service_name_in_the_response_is_discarded() -> None:
    count = fixture("timeseries-request-count.json")
    bad = json.loads(json.dumps(count["timeSeries"][0]))
    bad["resource"]["labels"]["service_name"] = "Bad Service"
    count["timeSeries"].append(bad)
    recorder = Recorder(
        pages={COUNT: [count], "ALIGN_PERCENTILE_50": [], "ALIGN_PERCENTILE_95": []}
    )
    points = points_of(recorder)
    assert {p["service"] for p in points} == {"orders-sync", "billing-api"}


def test_exhausted_quota_becomes_rate_limit_with_a_wait() -> None:
    with pytest.raises(ConnectorError) as raised:
        points_of(Recorder(status=429))
    assert raised.value.kind == "rate_limit"
    assert raised.value.retry_after == 60


def test_403_says_whether_the_api_is_disabled() -> None:
    result = asyncio.run(connector(Recorder(status=403)).test_connection(Secret(KEY), CONFIG))
    assert not result.ok
    assert "Cloud Monitoring API is disabled" in result.message
    assert "roles/monitoring.viewer" not in result.message


def test_403_without_permission_says_which_role_to_grant() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        return httpx.Response(403, json=fixture("permission-denied.json"))

    gcp = GcpMonitoringConnector(
        transport=httpx.MockTransport(handler), clock=lambda: NOW, sleep=lambda _: asyncio.sleep(0)
    )
    result = asyncio.run(gcp.test_connection(Secret(KEY), CONFIG))
    assert not result.ok
    assert "monitoring.timeSeries.list" in result.message
    assert "roles/monitoring.viewer" in result.message
    assert "soren-reader@acme-integracoes.iam.gserviceaccount.com" in result.message


def test_the_call_ceiling_interrupts_with_a_warning() -> None:
    batches = collect(Recorder(), {**CONFIG, "max_api_calls": 1})
    assert len(batches) == 1
    assert batches[0].meta["calls_ceiling_reached"] is True
    assert batches[0].meta["api_calls"] == 1


def test_only_closed_windows_are_delivered_and_the_checkpoint_advances() -> None:
    recorder = Recorder(pages={COUNT: [], "ALIGN_PERCENTILE_50": [], "ALIGN_PERCENTILE_95": []})
    batches = collect(recorder, {**CONFIG, "bucket_seconds": 900, "backfill_hours": 24})
    # 24 h with the 5-minute metric delay: closed windows of 900 s, delivered in 6 h spans.
    assert [batch.checkpoint["until"] for batch in batches] == [
        "2026-12-16T20:00:00Z",
        "2026-12-17T02:00:00Z",
        "2026-12-17T08:00:00Z",
        "2026-12-17T14:00:00Z",
    ]
    # The read goes up to now - 5 minutes: metrics take up to 120 s to become visible.
    assert recorder.requests[-3]["interval.endTime"] == "2026-12-17T14:00:00Z"


def test_resuming_rereads_the_last_two_windows() -> None:
    recorder = Recorder()
    collect(recorder, checkpoint={"until": "2026-12-17T14:00:00Z"})
    first = recorder.requests[0]
    assert first["interval.startTime"] == "2026-12-17T13:50:00Z"
    assert first["interval.endTime"] == "2026-12-17T14:05:00Z"


def test_a_checkpoint_without_a_new_window_delivers_nothing() -> None:
    recorder = Recorder()
    assert collect(recorder, checkpoint={"until": "2026-12-17T14:05:00Z"}) == []


def test_the_initial_backfill_runs_in_windows_of_at_most_6_hours() -> None:
    recorder = Recorder()
    batches = collect(recorder, {**CONFIG, "backfill_hours": 168, "max_api_calls": 1000})
    assert len(batches) == 28
    assert batches[0].checkpoint["until"] == "2026-12-10T20:10:00Z"
    assert batches[-1].checkpoint["until"] == "2026-12-17T14:05:00Z"


def test_the_preview_counts_the_services_with_metrics() -> None:
    recorder = Recorder()
    result = asyncio.run(connector(recorder).test_connection(Secret(KEY), CONFIG, preview=True))
    assert result.ok
    assert "2 Cloud Run services with metrics" in result.message


def test_the_test_without_preview_is_one_small_query() -> None:
    recorder = Recorder()
    result = asyncio.run(connector(recorder).test_connection(Secret(KEY), CONFIG))
    assert result.ok
    assert len(recorder.requests) == 1
    assert recorder.requests[0]["pageSize"] == "1"


@pytest.mark.parametrize(
    "config",
    [
        {"auth": "key"},
        {**CONFIG, "project_id": "X"},
        {**CONFIG, "services": ["Bad Service"]},
        {**CONFIG, "services": [f"s{n}" for n in range(201)]},
        {**CONFIG, "bucket_seconds": 3600},
        {**CONFIG, "backfill_hours": 12},
        {**CONFIG, "requests_per_minute": 0},
        {**CONFIG, "max_api_calls": "60"},
    ],
)
def test_an_invalid_config_reports_the_field(config: dict[str, Any]) -> None:
    assert GcpMonitoringConnector().validate_config(config)


@pytest.mark.parametrize(
    "config",
    [
        {"project_id": "acme-integracoes"},
        {**CONFIG, "bucket_seconds": 900},
        {**CONFIG, "max_api_calls": 10},
    ],
)
def test_a_valid_config_has_no_errors(config: dict[str, Any]) -> None:
    assert GcpMonitoringConnector().validate_config(config) == {}


def test_e2e_endpoints_accept_monitoring_only_on_loopback() -> None:
    assert Endpoints.from_environment({}).monitoring == "https://monitoring.googleapis.com/v3"
    local = Endpoints.from_environment({"SOREN_GCP_MONITORING_URL": "http://127.0.0.1:8095/v3"})
    assert local.monitoring == "http://127.0.0.1:8095/v3"
    with pytest.raises(ValueError, match="loopback"):
        Endpoints.from_environment({"SOREN_GCP_MONITORING_URL": "https://example.com/v3"})


class TestGcpMonitoringContract(ConnectorContractTests):
    def make_connector(self) -> GcpMonitoringConnector:
        return connector(Recorder())

    def valid_config(self) -> dict[str, Any]:
        return CONFIG

    def invalid_config(self) -> dict[str, Any]:
        return {"project_id": "x"}

    def secret(self) -> str:
        return KEY

    def test_retomar_do_checkpoint_nao_repete_eventos(self) -> None:
        # The connector produces no events, only metric points; the reread of the last two
        # windows is absorbed by the E4 upsert.
        pytest.skip("no events; the window overlap is absorbed by the E4 upsert")
