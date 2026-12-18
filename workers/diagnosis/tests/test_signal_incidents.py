"""The signal incident sweep (delivery 6, B2) against a real Postgres. Runs with
`INTEGRATION_DB_URL` (the CI E2E job); the signal tables and the `incidents.origin` column
land with the delivery-6 migrations (Supabase #196/#197/#198), which the test base does not
apply yet, so the tests skip until then. Nothing here calls a real GCP."""

import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from soren_diagnosis_worker.signals import evaluate_signals
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

URL = os.environ.get("INTEGRATION_DB_URL")
pytestmark = pytest.mark.skipif(URL is None, reason="no INTEGRATION_DB_URL")

NOW = datetime.now(UTC).replace(microsecond=0)
SERVICE = "orders-sync"


async def one(engine: AsyncEngine, sql: str, **params: object) -> Any:
    async with engine.begin() as connection:
        return (await connection.execute(text(sql), params)).first()


async def run(engine: AsyncEngine, sql: str, **params: object) -> None:
    async with engine.begin() as connection:
        await connection.execute(text(sql), params)


async def ready(engine: AsyncEngine) -> bool:
    """The sweep needs the delivery-6 migrations: the two signal tables and the `origin`
    column on `soren.incidents` (Supabase #196/#197/#198)."""
    async with engine.connect() as connection:
        tables = (
            await connection.execute(
                text(
                    "select table_name from information_schema.tables"
                    " where table_schema = 'soren'"
                    " and table_name in ('service_metrics', 'incident_signals',"
                    " 'signal_settings')"
                )
            )
        ).fetchall()
    column = await one(
        engine,
        "select 1 from information_schema.columns where table_schema = 'soren'"
        " and table_name = 'incidents' and column_name = 'origin'",
    )
    return len(tables) == 3 and column is not None


@pytest_asyncio.fixture
async def signal_setup(
    engine: AsyncEngine, tenant: dict[str, str]
) -> AsyncIterator[dict[str, str]]:
    """One Integration (`hml` by default, so the severity starts at the rule base) with an
    active `gcp_monitoring` connector reading up to `NOW`."""
    if not await ready(engine):
        pytest.skip(
            "delivery-6 migrations not in the test base yet: waiting on Supabase #196/#197/#198"
        )
    ids = {
        "tenant": tenant["tenant"],
        "integration": str(uuid4()),
        "connector": str(uuid4()),
    }
    await run(
        engine,
        "insert into soren.integrations (id, tenant_id, name, source_system, target_system,"
        " environment) values (cast(:i as uuid), cast(:t as uuid), 'Pedidos GCP', 'gcp',"
        " 'gcp', :env)",
        i=ids["integration"],
        t=ids["tenant"],
        env="hml",
    )
    await set_connector(engine, ids, NOW)
    yield ids
    await run(
        engine,
        "delete from soren.signal_settings where tenant_id = cast(:t as uuid)",
        t=ids["tenant"],
    )
    await run(
        engine,
        "delete from soren.service_metrics where tenant_id = cast(:t as uuid)",
        t=ids["tenant"],
    )
    await run(
        engine, "delete from soren.connectors where tenant_id = cast(:t as uuid)", t=ids["tenant"]
    )


async def set_connector(
    engine: AsyncEngine, ids: dict[str, str], until: datetime, status: str = "active"
) -> None:
    await run(
        engine,
        "insert into soren.connectors (id, tenant_id, integration_id, provider, name, status,"
        " checkpoint) values (cast(:c as uuid), cast(:t as uuid), cast(:i as uuid),"
        " 'gcp_monitoring', 'Monitoring', :s, cast(:cp as jsonb))"
        " on conflict (id) do update set status = excluded.status,"
        " checkpoint = excluded.checkpoint",
        c=ids["connector"],
        t=ids["tenant"],
        i=ids["integration"],
        s=status,
        cp=json.dumps({"until": until.isoformat().replace("+00:00", "Z")}),
    )


async def points(
    engine: AsyncEngine, ids: dict[str, str], starts: list[datetime], **values: Any
) -> None:
    """Monitoring rows for one service: the columns the rules read, the rest default."""
    for start in starts:
        await run(
            engine,
            "insert into soren.service_metrics (tenant_id, integration_id, connector_id,"
            " app_type, service, bucket_start, bucket_seconds, source, request_count,"
            " error_count, timeout_count, latency_p50_ms, latency_p95_ms)"
            " values (cast(:t as uuid), cast(:i as uuid), cast(:c as uuid), 'cloud_run',"
            " :s, cast(:b as timestamptz), 300, 'monitoring', :rc, :ec, :tc, :p50, :p95)"
            " on conflict (connector_id, app_type, service, bucket_start, bucket_seconds,"
            " source) do update set request_count = excluded.request_count,"
            " error_count = excluded.error_count, timeout_count = excluded.timeout_count,"
            " latency_p50_ms = excluded.latency_p50_ms, latency_p95_ms = excluded.latency_p95_ms",
            t=ids["tenant"],
            i=ids["integration"],
            c=ids["connector"],
            s=SERVICE,
            b=start.isoformat(),
            rc=values.get("request_count", 12),
            ec=values.get("error_count", 0),
            tc=values.get("timeout_count", 0),
            p50=values.get("latency_p50_ms", 100.0),
            p95=values.get("latency_p95_ms", 100.0),
        )


async def incident(engine: AsyncEngine, ids: dict[str, str]) -> Any:
    return await one(
        engine,
        "select i.id::text, i.origin, i.category, i.rule_code, i.rule_version, i.severity,"
        " i.status, i.execution_count, i.title, s.service, s.app_type, s.observed, s.peak,"
        " s.threshold, s.unit, s.window_minutes, s.first_breach_at, s.last_breach_at,"
        " jsonb_array_length(s.series) as series_size"
        " from soren.incidents i join soren.incident_signals s"
        " on s.tenant_id = i.tenant_id and s.incident_id = i.id"
        " where i.tenant_id = cast(:t as uuid) and i.integration_id = cast(:g as uuid)",
        t=ids["tenant"],
        g=ids["integration"],
    )


async def outbox_of(engine: AsyncEngine, incident_id: str) -> list[str]:
    rows = await one(
        engine,
        "select array_agg(topic order by created_at, id) as topics from soren.outbox_messages"
        " where topic in ('incident.opened', 'incident.updated')"
        " and payload ->> 'incident_id' = :i",
        i=incident_id,
    )
    return list(rows.topics or []) if rows else []


async def enable(
    engine: AsyncEngine, ids: dict[str, str], kind: str, params: dict[str, Any]
) -> None:
    await run(
        engine,
        "insert into soren.signal_settings (tenant_id, integration_id, signal_kind, enabled,"
        " params) values (cast(:t as uuid), cast(:g as uuid), :k, true, cast(:p as jsonb))"
        " on conflict (integration_id, signal_kind) do update set enabled = true,"
        " params = excluded.params",
        t=ids["tenant"],
        g=ids["integration"],
        k=kind,
        p=json.dumps(params),
    )


@pytest.mark.asyncio
async def test_a_sustained_latency_breach_opens_one_signal_incident(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    ids = signal_setup
    # Two buckets of the window (10 min) above 2 s, with the sample floor met.
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        latency_p95_ms=2500.0,
    )
    counts = await evaluate_signals(engine)
    assert counts == {"opened": 1}
    found = await incident(engine, ids)
    assert found.origin == "signal"
    assert found.category == "SIGNAL_LATENCY"
    assert found.rule_code == "SIG-LATENCY"
    assert found.rule_version == "1"
    assert found.execution_count == 0
    assert found.service == SERVICE
    assert found.app_type == "cloud_run"
    assert found.observed == 2500
    assert found.peak == 2500
    assert found.threshold == 2000
    assert found.unit == "ms"
    assert found.window_minutes == 10
    assert found.title == f"Lentidão · {SERVICE}"
    # hml: the base severity of latency, no production bump.
    assert found.severity == "medium"
    # The first breach is the start of the streak: the oldest bucket of the window.
    assert found.first_breach_at == datetime.fromisoformat(
        (NOW - timedelta(seconds=600)).isoformat()
    )
    opened = await one(
        engine,
        "select payload from soren.outbox_messages where topic = 'incident.opened'"
        " and payload ->> 'incident_id' = :i",
        i=found.id,
    )
    assert opened is not None
    assert opened.payload.get("execution_id") is None
    # The same state again: nothing new is published (RF10), the incident just updates.
    counts = await evaluate_signals(engine)
    assert counts == {"updated": 1}
    assert await outbox_of(engine, found.id) == ["incident.opened"]
    # Two runs never duplicate the incident.
    total = await one(
        engine,
        "select count(*) as n from soren.incidents where tenant_id = cast(:t as uuid)"
        " and integration_id = cast(:g as uuid) and origin = 'signal'",
        t=ids["tenant"],
        g=ids["integration"],
    )
    assert total.n == 1


@pytest.mark.asyncio
async def test_a_bigger_breach_raises_the_severity_and_a_smaller_one_never_lowers_it(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    ids = signal_setup
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        latency_p95_ms=2500.0,
    )
    await evaluate_signals(engine)
    found = await incident(engine, ids)
    assert found.severity == "medium"
    # 3 x the limit in `hml` stays under the option-B cap: the rise only comes after the
    # Integration moves to `prd` (the cap is never a downgrade in the other direction).
    await run(
        engine,
        "update soren.integrations set environment = 'prd' where id = cast(:g as uuid)",
        g=ids["integration"],
    )
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        latency_p95_ms=6000.0,
    )
    counts = await evaluate_signals(engine)
    assert counts == {"updated": 1, "escalated": 1}
    assert (await incident(engine, ids)).severity == "high"
    assert await outbox_of(engine, found.id) == ["incident.opened", "incident.updated"]
    # Back to a small breach: the severity only goes up (RF09), and nothing is published.
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        latency_p95_ms=2500.0,
    )
    counts = await evaluate_signals(engine)
    assert counts == {"updated": 1}
    assert (await incident(engine, ids)).severity == "high"
    assert await outbox_of(engine, found.id) == ["incident.opened", "incident.updated"]


@pytest.mark.asyncio
async def test_a_signal_back_to_normal_for_30_min_resolves_and_a_new_breach_reopens(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    ids = signal_setup
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        latency_p95_ms=2500.0,
    )
    await evaluate_signals(engine)
    found = await incident(engine, ids)
    # The condition turns false: 30 min later (a later watermark) the sweep resolves it.
    later = NOW + timedelta(minutes=30)
    await points(
        engine,
        ids,
        [later - timedelta(seconds=300), later - timedelta(seconds=600)],
        latency_p95_ms=100.0,
    )
    await set_connector(engine, ids, later)
    counts = await evaluate_signals(engine)
    assert counts == {"resolved": 1}
    row = await one(
        engine,
        "select status, resolved_at, resolution_note from soren.incidents"
        " where id = cast(:i as uuid)",
        i=found.id,
    )
    assert row.status == "resolved"
    assert row.resolution_note is not None
    assert await outbox_of(engine, found.id) == ["incident.opened"]
    # A new violation starting after the resolution, within 24 h: the same incident reopens.
    again = later + timedelta(minutes=20)
    await points(
        engine,
        ids,
        [again - timedelta(seconds=k * 300) for k in (1, 2, 3, 4)],
        latency_p95_ms=2500.0,
    )
    await set_connector(engine, ids, again)
    counts = await evaluate_signals(engine)
    assert counts == {"reopened": 1}
    assert (await incident(engine, ids)).status == "open"
    assert await outbox_of(engine, found.id) == ["incident.opened", "incident.updated"]


@pytest.mark.asyncio
async def test_resolved_with_the_violation_still_up_it_waits_for_a_new_run(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    ids = signal_setup
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        latency_p95_ms=2500.0,
    )
    await evaluate_signals(engine)
    found = await incident(engine, ids)
    # A person resolves it while the signal is still breaching (RF08).
    await run(
        engine,
        "update soren.incidents set status = 'resolved', resolved_at = :at,"
        " resolution_note = 'manual' where id = cast(:i as uuid)",
        i=found.id,
        at=NOW + timedelta(minutes=5),
    )
    # The next sweep finds the same breach standing: it neither reopens nor opens another.
    counts = await evaluate_signals(engine)
    assert "opened" not in counts
    assert "reopened" not in counts
    assert await outbox_of(engine, found.id) == ["incident.opened"]


@pytest.mark.asyncio
async def test_a_stale_or_paused_connector_freezes_the_signals(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    ids = signal_setup
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        latency_p95_ms=2500.0,
    )
    # The watermark is 20 min old: nothing opens (section 4.1).
    await set_connector(engine, ids, NOW - timedelta(minutes=20))
    assert await evaluate_signals(engine) == {}
    # A paused connector is not evaluated either.
    await set_connector(engine, ids, NOW, status="paused")
    assert await evaluate_signals(engine) == {}
    assert await incident(engine, ids) is None


@pytest.mark.asyncio
async def test_a_historical_breach_never_opens_a_retroactive_incident(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    ids = signal_setup
    # The violation is 20 h old and the window ends at the watermark: backfill never opens
    # an incident after the fact (RF13).
    await points(engine, ids, [NOW - timedelta(hours=20)], latency_p95_ms=2500.0)
    assert await evaluate_signals(engine) == {}
    assert await incident(engine, ids) is None


@pytest.mark.asyncio
async def test_below_the_sample_floor_nothing_opens(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    ids = signal_setup
    # 8 calls in the window: under the floor of 10, even with the p95 up.
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        request_count=4,
        latency_p95_ms=2500.0,
    )
    assert await evaluate_signals(engine) == {}
    assert await incident(engine, ids) is None


@pytest.mark.asyncio
async def test_settings_turn_a_signal_on_with_its_own_limits(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    ids = signal_setup
    # Stopped is off by default: a silent window alone opens nothing.
    await points(engine, ids, [NOW - timedelta(days=2)], request_count=100)
    counts = await evaluate_signals(engine)
    assert "opened" not in counts
    # The row in `signal_settings` turns it on (RF04): the incident opens with the proof of
    # life of the 7 days before.
    await enable(engine, ids, "stopped", {})
    counts = await evaluate_signals(engine)
    assert counts == {"opened": 1}
    found = await incident(engine, ids)
    assert found.category == "SIGNAL_STOPPED"
    assert found.rule_code == "SIG-STOPPED"
    assert found.observed == 0
    assert found.threshold == 30
    assert found.unit == "count"
    # `hml`: even the `high` base of `stopped` stays under the option-B cap.
    assert found.severity == "medium"
    assert found.first_breach_at == datetime.fromisoformat((NOW - timedelta(days=2)).isoformat())


@pytest.mark.asyncio
async def test_volume_settings_open_on_both_sides_of_the_range(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    ids = signal_setup
    await enable(engine, ids, "volume", {"min_requests": 10, "max_requests": 100})
    # 120 calls in the window: above the maximum.
    await points(
        engine, ids, [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)], request_count=60
    )
    assert await evaluate_signals(engine) == {"opened": 1}
    found = await incident(engine, ids)
    assert found.category == "SIGNAL_VOLUME"
    assert found.observed == 120
    assert found.threshold == 100


@pytest.mark.asyncio
async def test_an_error_rate_breach_opens_the_errors_signal(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    ids = signal_setup
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        request_count=200,
        error_count=11,
    )
    assert await evaluate_signals(engine) == {"opened": 1}
    found = await incident(engine, ids)
    assert found.category == "SIGNAL_ERRORS"
    assert found.rule_code == "SIG-ERRORS"
    # `hml`: the option-B cap keeps the errors signal at medium.
    assert found.severity == "medium"
    assert found.unit == "percent"


@pytest.mark.asyncio
async def test_outside_prd_a_signal_incident_never_reaches_critical_so_no_automatic_ai(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    from soren_diagnosis_worker.diagnose import open_automatic

    ids = signal_setup
    # 25% of errors with 200 calls in the window: magnitude critical in `prd`, capped at
    # medium in `hml`, so the automatic AI diagnosis never fires there (option B).
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        request_count=100,
        error_count=50,
    )
    assert await evaluate_signals(engine) == {"opened": 1}
    found = await incident(engine, ids)
    assert found.severity == "medium"
    await run(
        engine,
        "update soren.tenants set auto_diagnose_critical = true where id = cast(:t as uuid)",
        t=ids["tenant"],
    )
    # Never reaches the LLM: there is no critical incident to diagnose.
    assert await open_automatic(engine, {"incident_id": found.id}) is None


@pytest.mark.asyncio
async def test_automatic_diagnosis_runs_for_a_critical_signal_incident(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    from soren_diagnosis_worker.diagnose import open_automatic

    ids = signal_setup
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        request_count=200,
        error_count=50,
    )
    await evaluate_signals(engine)
    found = await incident(engine, ids)
    await run(
        engine,
        "update soren.incidents set severity = 'critical' where id = cast(:i as uuid)",
        i=found.id,
    )
    await run(
        engine,
        "update soren.tenants set auto_diagnose_critical = true where id = cast(:t as uuid)",
        t=ids["tenant"],
    )
    # The RF11 exception ended in delivery 7: the same rule as the executions incidents -
    # only critical, only with the option on, one diagnosis per incident. This test never
    # reaches the LLM: `open_automatic` only creates the row and queues the request.
    created = await open_automatic(engine, {"incident_id": found.id})
    assert created is not None
    assert await open_automatic(engine, {"incident_id": found.id}) is None


@pytest.mark.asyncio
async def test_the_diagnosis_of_a_signal_incident_publishes_the_signal_evidence(
    engine: AsyncEngine, signal_setup: dict[str, str]
) -> None:
    from types import SimpleNamespace

    from soren_diagnosis_engine.diagnosis.rules_only import signal_draft
    from soren_diagnosis_worker.diagnose import DbLoader, publish

    ids = signal_setup
    column = await one(
        engine,
        "select 1 as ok from information_schema.columns where table_schema = 'soren'"
        " and table_name = 'diagnosis_evidence' and column_name = 'signal_id'",
    )
    if column is None:
        pytest.skip(
            "diagnosis_evidence.signal_id not in the test base yet: waiting on Supabase #199"
        )
    await points(
        engine,
        ids,
        [NOW - timedelta(seconds=300), NOW - timedelta(seconds=600)],
        latency_p95_ms=2500.0,
    )
    await evaluate_signals(engine)
    found = await incident(engine, ids)
    diagnosis_id = str(uuid4())
    await run(
        engine,
        "insert into soren.diagnoses (id, tenant_id, incident_id, version, requested_mode, mode,"
        " processing_key, status) values (:d, :t, :i, 1, 'rules_only', 'rules_only', :k,"
        " 'running')",
        d=diagnosis_id,
        t=ids["tenant"],
        i=found.id,
        k=f"teste:{diagnosis_id}",
    )
    loader = DbLoader(engine, ids["tenant"], found.id, None)
    info = await loader.incident()
    assert info is not None
    signal = (await loader.signal())[0]
    assert signal.kind == "latency"
    assert signal.observed == 2500
    assert len(signal.series) == 2
    draft = signal_draft(info, signal, mode="rules_only")
    assert await publish(engine, SimpleNamespace(tenant_id=ids["tenant"], id=diagnosis_id), draft)
    row = await one(
        engine,
        "select kind, signal_id::text, event_id, chunk_id, rule_match_id from"
        " soren.diagnosis_evidence where diagnosis_id = cast(:d as uuid)",
        d=diagnosis_id,
    )
    # The guard of the evidence accepts exactly one reference: the signal row alone.
    assert row.kind == "signal"
    assert row.signal_id == signal.id
    assert row.event_id is None
    assert row.chunk_id is None
    assert row.rule_match_id is None
