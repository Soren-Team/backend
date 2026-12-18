"""Sincronização contra Postgres real. Roda com INTEGRATION_DB_URL (job de E2E do CI)."""

import json
import os
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from soren_connector_worker.schedule import enqueue_due
from soren_connector_worker.sync import claim, execute, finish, store_batch, sync_connector
from soren_connectors.base import Batch
from soren_connectors.registry import REGISTRY
from soren_connectors.runtime import RetryPolicy
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

URL = os.environ.get("INTEGRATION_DB_URL")
pytestmark = pytest.mark.skipif(URL is None, reason="sem INTEGRATION_DB_URL")
FAST = RetryPolicy(attempts=2, base_seconds=0.01, max_seconds=0.01, batch_timeout=2)


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    assert URL is not None
    created = create_async_engine(
        URL.replace("postgresql://", "postgresql+asyncpg://", 1), poolclass=NullPool
    )
    yield created
    await created.dispose()


async def one(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with engine.begin() as connection:
        return (await connection.execute(text(sql), params)).mappings().first()


async def run(engine: AsyncEngine, sql: str, **params: Any) -> None:
    async with engine.begin() as connection:
        await connection.execute(text(sql), params)


@pytest_asyncio.fixture
async def tenant(engine: AsyncEngine) -> AsyncIterator[dict[str, str]]:
    ids = {"tenant": str(uuid4()), "integration": str(uuid4())}
    await run(
        engine,
        "insert into public.organizations (id, name, slug) values (:t, 'T', :s)",
        t=ids["tenant"],
        s=f"t-{ids['tenant'][:30]}",
    )
    await run(engine, "insert into soren.tenants (id) values (:t)", t=ids["tenant"])
    await run(
        engine,
        "insert into soren.integrations (id, tenant_id, name, source_system, target_system,"
        " environment) values (:i, :t, 'Pedidos', 'salesforce', 'sap', 'prd')",
        i=ids["integration"],
        t=ids["tenant"],
    )
    yield ids
    # The delivery-4 table exists only after Hao's migration lands in the submodule.
    if await table_exists(engine, "service_metrics"):
        await run(engine, "delete from soren.service_metrics where tenant_id = :t", t=ids["tenant"])
    for table in (
        "usage_records",
        "outbox_messages",
        "ingestion_batches",
        "connector_syncs",
        "connectors",
        "integrations",
    ):
        await run(engine, f"delete from soren.{table} where tenant_id = :t", t=ids["tenant"])  # noqa: S608
    await run(engine, "delete from soren.tenants where id = :t", t=ids["tenant"])
    await run(engine, "delete from public.organizations where id = :t", t=ids["tenant"])


async def table_exists(engine: AsyncEngine, table: str) -> bool:
    found = await one(
        engine,
        "select 1 as ok from information_schema.tables"
        " where table_schema = 'soren' and table_name = :n",
        n=table,
    )
    return found is not None


@pytest_asyncio.fixture
async def metrics_table(engine: AsyncEngine) -> AsyncIterator[None]:
    """The `soren.service_metrics` tests wait for Hao's migration (spec 6.1) to reach the
    submodule the CI job applies."""
    if not await table_exists(engine, "service_metrics"):
        pytest.skip("soren.service_metrics does not exist yet: waiting on the migration")
    yield


async def connector(engine: AsyncEngine, ids: dict[str, str], config: dict[str, Any]) -> str:
    connector_id = str(uuid4())
    await run(
        engine,
        "insert into soren.connectors (id, tenant_id, integration_id, provider, name, config,"
        " secret_id) values (cast(:c as uuid), :t, :i, 'fake', 'Fake', cast(:cfg as jsonb),"
        " vault.create_secret('segredo', 'soren/connector/' || cast(:c as text)))",
        c=connector_id,
        t=ids["tenant"],
        i=ids["integration"],
        cfg=json.dumps(config),
    )
    return connector_id


async def state(engine: AsyncEngine, connector_id: str) -> Any:
    return await one(
        engine,
        "select status, consecutive_failures, checkpoint, last_error,"
        " next_run_at > now() + interval '3 minutes' as later,"
        " (select count(*) from soren.ingestion_batches b where b.connector_id = c.id) as batches,"
        " (select count(*) from soren.outbox_messages o where o.topic = 'ingestion.raw'"
        "   and o.payload ->> 'batch_id' in (select id::text from soren.ingestion_batches b"
        "   where b.connector_id = c.id)) as messages"
        " from soren.connectors c where id = :c",
        c=connector_id,
    )


async def sync(engine: AsyncEngine, connector_id: str) -> str:
    return await sync_connector({"connector_id": connector_id}, engine, REGISTRY, FAST)


@pytest.mark.asyncio
async def test_sincronizacao_grava_lotes_checkpoint_e_reagenda(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    connector_id = await connector(engine, tenant, {"pages": 3, "page_size": 2})
    assert await sync(engine, connector_id) == "succeeded"
    current = await state(engine, connector_id)
    assert current["status"] == "active"
    assert current["checkpoint"] == {"page": 3}
    assert (current["batches"], current["messages"]) == (3, 3)
    sync_row = await one(
        engine,
        "select status, records, checkpoint_from, checkpoint_to from soren.connector_syncs"
        " where connector_id = :c",
        c=connector_id,
    )
    assert dict(sync_row) == {
        "status": "succeeded",
        "records": 6,
        "checkpoint_from": None,
        "checkpoint_to": {"page": 3},
    }
    events = await one(
        engine,
        "select events -> 0 ->> 'integration_id' as integration from soren.ingestion_batches"
        " where connector_id = :c limit 1",
        c=connector_id,
    )
    assert events["integration"] == tenant["integration"]


@pytest.mark.asyncio
async def test_queda_no_meio_retoma_do_ultimo_checkpoint(
    engine: AsyncEngine, tenant: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import soren_connector_worker.sync as module

    connector_id = await connector(engine, tenant, {"pages": 4, "page_size": 1})
    original = module.store_batch
    calls = 0

    async def dying(*args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise KeyboardInterrupt("worker morreu")
        await original(*args, **kwargs)

    monkeypatch.setattr(module, "store_batch", dying)
    with pytest.raises(KeyboardInterrupt):
        await sync(engine, connector_id)
    assert (await state(engine, connector_id))["checkpoint"] == {"page": 2}

    monkeypatch.setattr(module, "store_batch", original)
    # A Sincronização interrompida segura a vez até o prazo vencer.
    assert await sync(engine, connector_id) == "busy"
    await run(
        engine,
        "update soren.connector_syncs set started_at = now() - interval '1 hour'"
        " where connector_id = :c",
        c=connector_id,
    )
    assert await sync(engine, connector_id) == "succeeded"
    current = await state(engine, connector_id)
    assert (current["checkpoint"], current["batches"]) == ({"page": 4}, 4)
    interrupted = await one(
        engine,
        "select count(*) as n from soren.connector_syncs where connector_id = :c"
        " and status = 'failed' and error = 'Sincronização interrompida'",
        c=connector_id,
    )
    assert interrupted["n"] == 1


@pytest.mark.asyncio
async def test_erro_de_autenticacao_pausa_o_conector(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    connector_id = await connector(
        engine, tenant, {"pages": 2, "fail": {"page": 1, "kind": "auth", "times": 1}}
    )
    assert await sync(engine, connector_id) == "failed"
    current = await state(engine, connector_id)
    assert current["status"] == "paused"
    assert current["last_error"] == "Credencial recusada pelo provedor (401)."
    reason = await one(
        engine, "select paused_reason from soren.connectors where id = :c", c=connector_id
    )
    assert reason["paused_reason"] == "auth"
    assert await sync(engine, connector_id) == "ignored"


@pytest.mark.asyncio
async def test_tres_falhas_seguidas_marcam_failing_com_backoff(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    connector_id = await connector(
        engine, tenant, {"pages": 2, "fail": {"page": 1, "kind": "transient", "times": 99}}
    )
    for expected in (1, 2):
        assert await sync(engine, connector_id) == "failed"
        current = await state(engine, connector_id)
        assert (current["status"], current["consecutive_failures"]) == ("active", expected)
        assert not current["later"]
    assert await sync(engine, connector_id) == "failed"
    current = await state(engine, connector_id)
    assert (current["status"], current["consecutive_failures"]) == ("failing", 3)
    assert current["later"]


@pytest.mark.asyncio
async def test_agendador_enfileira_cada_conector_vencido_uma_vez(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    due = await connector(engine, tenant, {"pages": 1})
    later = await connector(engine, tenant, {"pages": 1})
    await run(
        engine,
        "update soren.connectors set next_run_at = now() + interval '1 hour' where id = :c",
        c=later,
    )
    await enqueue_due(engine)
    await enqueue_due(engine)
    queued = await one(
        engine,
        "select array_agg(payload ->> 'connector_id') as ids from soren.outbox_messages"
        " where topic = 'connector.sync' and tenant_id = :t",
        t=tenant["tenant"],
    )
    assert queued["ids"] == [due]


@pytest.mark.asyncio
async def test_erro_inesperado_registra_a_falha_em_vez_de_prender_a_sincronizacao(
    engine: AsyncEngine, tenant: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import soren_connector_worker.sync as module

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(module, "store_batch", broken)
    connector_id = await connector(engine, tenant, {"pages": 1})
    assert await sync(engine, connector_id) == "failed"
    current = await state(engine, connector_id)
    assert (current["consecutive_failures"], current["last_error"]) == (
        1,
        "Erro inesperado na Sincronização.",
    )
    monkeypatch.undo()
    assert await sync(engine, connector_id) == "succeeded"


@pytest.mark.asyncio
async def test_desativacao_durante_a_sincronizacao_vale(
    engine: AsyncEngine, tenant: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import soren_connector_worker.sync as module

    connector_id = await connector(engine, tenant, {"pages": 1})
    original = module.store_batch

    async def disable_meanwhile(*args: Any, **kwargs: Any) -> None:
        await run(
            engine, "update soren.connectors set status = 'disabled' where id = :c", c=connector_id
        )
        await original(*args, **kwargs)

    monkeypatch.setattr(module, "store_batch", disable_meanwhile)
    assert await sync(engine, connector_id) == "succeeded"
    assert (await state(engine, connector_id))["status"] == "disabled"


@pytest.mark.asyncio
async def test_config_nova_no_meio_da_sincronizacao_nao_herda_o_checkpoint_antigo(
    engine: AsyncEngine, tenant: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import soren_connector_worker.sync as module

    connector_id = await connector(engine, tenant, {"pages": 3})
    original = module.store_batch

    async def config_changes(*args: Any, **kwargs: Any) -> None:
        await run(
            engine,
            "update soren.connectors set checkpoint = null, config_version = config_version + 1"
            " where id = :c",
            c=connector_id,
        )
        await original(*args, **kwargs)

    monkeypatch.setattr(module, "store_batch", config_changes)
    await sync(engine, connector_id)
    assert (await state(engine, connector_id))["checkpoint"] is None


@pytest.mark.asyncio
async def test_cota_de_eventos_esgotada_nao_conta_como_falha_do_conector(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    connector_id = await connector(engine, tenant, {"pages": 2, "page_size": 2})
    await run(
        engine,
        "insert into soren.usage_records (tenant_id, resource, period_start, quantity)"
        " values (:t, 'events_ingested', soren.usage_period('events_ingested'), 3300001)",
        t=tenant["tenant"],
    )
    for _ in range(3):
        assert await sync(engine, connector_id) == "failed"
    current = await state(engine, connector_id)
    assert (current["status"], current["consecutive_failures"]) == ("active", 0)
    assert current["last_error"].startswith("Cota de Eventos do mês esgotada")
    assert current["later"]
    assert current["batches"] == 0


@pytest.mark.asyncio
async def test_limite_diario_do_provedor_espera_a_janela_sem_falhar(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    connector_id = await connector(
        engine, tenant, {"pages": 2, "fail": {"page": 1, "kind": "api_limit", "times": 1}}
    )
    assert await sync(engine, connector_id) == "failed"
    current = await one(
        engine,
        "select status, paused_reason, consecutive_failures,"
        " next_run_at > now() + interval '50 minutes' as later"
        " from soren.connectors where id = :c",
        c=connector_id,
    )
    assert (current["status"], current["paused_reason"], current["consecutive_failures"]) == (
        "active",
        "api_limit",
        0,
    )
    assert current["later"]
    # Antes da janela, o agendador não o chama; depois, chama.
    await enqueue_due(engine)
    assert not await queued(engine, connector_id)
    await run(
        engine,
        "update soren.connectors set next_run_at = now() - interval '1 minute' where id = :c",
        c=connector_id,
    )
    await enqueue_due(engine)
    assert await queued(engine, connector_id)


@pytest.mark.asyncio
async def test_pausa_manual_durante_a_sincronizacao_vence_o_limite_de_api(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    connector_id = await connector(
        engine, tenant, {"pages": 2, "fail": {"page": 1, "kind": "api_limit", "times": 1}}
    )
    claimed = await claim(engine, connector_id)
    assert not isinstance(claimed, str)
    found, sync_id = claimed
    await run(
        engine,
        "update soren.connectors set status = 'paused', paused_reason = 'manual' where id = :c",
        c=connector_id,
    )
    result = await execute(engine, REGISTRY, FAST, found, sync_id)
    await finish(engine, found, sync_id, result)
    after = await one(
        engine, "select status, paused_reason from soren.connectors where id = :c", c=connector_id
    )
    assert (after["status"], after["paused_reason"]) == ("paused", "manual")


async def queued(engine: AsyncEngine, connector_id: str) -> bool:
    found = await one(
        engine,
        "select count(*) as n from soren.outbox_messages where topic = 'connector.sync'"
        " and payload ->> 'connector_id' = :c",
        c=connector_id,
    )
    return bool(found["n"])


# Delivery 4: metric points recorded into `soren.service_metrics`. The table comes from Hao's
# migration; until it reaches the submodule, the tests below skip. Not tested against real GCP.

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


async def connector_row(engine: AsyncEngine, connector_id: str) -> dict[str, Any]:
    row = await one(
        engine,
        "select id::text, tenant_id::text, integration_id::text, config_version"
        " from soren.connectors where id = cast(:c as uuid)",
        c=connector_id,
    )
    assert row is not None
    return dict(row)


async def stored_points(engine: AsyncEngine, connector_id: str) -> list[dict[str, Any]]:
    rows = await one(
        engine,
        "select count(*) as n,"
        " min(request_count) as request_count,"
        " min(latency_p95_ms) as latency_p95_ms,"
        " min(tenant_id::text) as tenant,"
        " min(integration_id::text) as integration"
        " from soren.service_metrics where connector_id = cast(:c as uuid)",
        c=connector_id,
    )
    assert rows is not None
    return [dict(rows)]


@pytest.mark.asyncio
async def test_a_points_only_batch_stores_metric_rows(
    engine: AsyncEngine, tenant: dict[str, str], metrics_table: None
) -> None:
    connector_id = await connector(engine, tenant, {})
    row = await connector_row(engine, connector_id)
    await store_batch(engine, row, str(uuid4()), Batch([], {"page": 1}, points=[dict(POINT)]))
    (stored,) = await stored_points(engine, connector_id)
    assert (stored["n"], stored["request_count"], stored["latency_p95_ms"]) == (1, 120, 480.0)
    assert (stored["tenant"], stored["integration"]) == (row["tenant_id"], row["integration_id"])


@pytest.mark.asyncio
async def test_a_mixed_batch_stores_events_and_points(
    engine: AsyncEngine, tenant: dict[str, str], metrics_table: None
) -> None:
    connector_id = await connector(engine, tenant, {"pages": 1, "points": 2})
    assert await sync(engine, connector_id) == "succeeded"
    current = await state(engine, connector_id)
    assert current["batches"] == 1
    (stored,) = await stored_points(engine, connector_id)
    assert stored["n"] == 2


@pytest.mark.asyncio
async def test_an_events_only_batch_stores_no_points(
    engine: AsyncEngine, tenant: dict[str, str], metrics_table: None
) -> None:
    connector_id = await connector(engine, tenant, {"pages": 2})
    assert await sync(engine, connector_id) == "succeeded"
    (stored,) = await stored_points(engine, connector_id)
    assert stored["n"] == 0


@pytest.mark.asyncio
async def test_an_invalid_point_is_discarded_without_breaking_the_sync(
    engine: AsyncEngine, tenant: dict[str, str], metrics_table: None
) -> None:
    connector_id = await connector(engine, tenant, {})
    row = await connector_row(engine, connector_id)
    bad = {**POINT, "request_count": -1, "service": "Orders-Sync"}
    await store_batch(engine, row, str(uuid4()), Batch([], {"page": 1}, points=[dict(POINT), bad]))
    (stored,) = await stored_points(engine, connector_id)
    assert stored["n"] == 1


@pytest.mark.asyncio
async def test_rerunning_the_same_batch_does_not_duplicate_points(
    engine: AsyncEngine, tenant: dict[str, str], metrics_table: None
) -> None:
    connector_id = await connector(engine, tenant, {})
    row = await connector_row(engine, connector_id)
    batch = Batch([], {"page": 1}, points=[dict(POINT)])
    await store_batch(engine, row, str(uuid4()), batch)
    again = {**POINT, "request_count": 200}
    await store_batch(engine, row, str(uuid4()), Batch([], {"page": 1}, points=[again]))
    (stored,) = await stored_points(engine, connector_id)
    assert (stored["n"], stored["request_count"]) == (1, 200)
