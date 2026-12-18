"""The signal-settings endpoints and the signal incident in the API (delivery 8, B5): every
role reads, only a manager writes (the same permission as the alert rules), the 422 of an
invalid parameter names the field, DELETE is idempotent, and the detail of a signal incident
brings `origin` and the signal with its series. Runs with `INTEGRATION_DB_URL`; skips while
the delivery-6 migrations are not in the test base."""

import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from soren_api.core.auth import Claims, get_claims
from soren_api.main import create_app
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

URL = os.environ.get("INTEGRATION_DB_URL")
pytestmark = pytest.mark.skipif(URL is None, reason="no INTEGRATION_DB_URL")

NOW = datetime.now(UTC).replace(microsecond=0)


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    assert URL is not None
    created = create_async_engine(
        URL.replace("postgresql://", "postgresql+asyncpg://", 1), poolclass=NullPool
    )
    yield created
    await created.dispose()


async def run(engine: AsyncEngine, sql: str, **params: Any) -> None:
    async with engine.begin() as connection:
        await connection.execute(text(sql), params)


async def ready(engine: AsyncEngine) -> bool:
    async with engine.begin() as connection:
        found = (
            await connection.execute(
                text(
                    "select count(*) as n from information_schema.tables"
                    " where table_schema = 'soren'"
                    " and table_name in ('signal_settings', 'incident_signals')"
                )
            )
        ).scalar()
    return found == 2


@pytest_asyncio.fixture
async def org(engine: AsyncEngine) -> AsyncIterator[dict[str, str]]:
    if not await ready(engine):
        pytest.skip("delivery-6 migrations not in the test base yet: waiting on Supabase #197/#198")
    ids = {
        "tenant": str(uuid4()),
        "integration": str(uuid4()),
        "manager": str(uuid4()),
        "viewer": str(uuid4()),
    }
    await run(
        engine,
        "insert into auth.users (id, instance_id, aud, role, email) values"
        " (:m, '00000000-0000-0000-0000-000000000000', 'authenticated', 'authenticated', :em),"
        " (:v, '00000000-0000-0000-0000-000000000000', 'authenticated', 'authenticated', :ev)",
        m=ids["manager"],
        v=ids["viewer"],
        em=f"g{ids['manager'][:8]}@a.test",
        ev=f"v{ids['viewer'][:8]}@a.test",
    )
    await run(
        engine,
        "insert into public.organizations (id, name, slug) values (:t, 'Sinais', :s)",
        t=ids["tenant"],
        s=f"sinais-{ids['tenant'][:8]}",
    )
    await run(engine, "insert into soren.tenants (id) values (:t)", t=ids["tenant"])
    await run(
        engine,
        "insert into public.organization_members (org_id, user_id, role)"
        " values (:t, :m, 'member'), (:t, :v, 'member')",
        t=ids["tenant"],
        m=ids["manager"],
        v=ids["viewer"],
    )
    await run(
        engine,
        "insert into soren.memberships (tenant_id, user_id, role)"
        " values (:t, :m, 'admin'), (:t, :v, 'viewer')",
        t=ids["tenant"],
        m=ids["manager"],
        v=ids["viewer"],
    )
    await run(
        engine,
        "insert into soren.integrations (id, tenant_id, name, source_system, target_system,"
        " environment) values (:i, :t, 'Pedidos GCP', 'gcp', 'gcp', 'prd')",
        i=ids["integration"],
        t=ids["tenant"],
    )
    yield ids
    for table in (
        "signal_settings",
        "service_metrics",
        "connectors",
        "incident_signals",
        "incidents",
    ):
        await run(
            engine,
            f"delete from soren.{table} where tenant_id = cast(:t as uuid)",  # noqa: S608
            t=ids["tenant"],
        )
    await run(
        engine,
        "delete from soren.outbox_messages where tenant_id = cast(:t as uuid)",
        t=ids["tenant"],
    )
    await run(engine, "delete from soren.tenants where id = cast(:t as uuid)", t=ids["tenant"])
    await run(
        engine, "delete from public.organizations where id = cast(:t as uuid)", t=ids["tenant"]
    )


def claims_of(ids: dict[str, str], user: str, role: str) -> Claims:
    raw = {
        "sub": user,
        "role": "authenticated",
        "aal": "aal2",
        "tenant_id": ids["tenant"],
        "tenant_role": role,
    }
    return Claims(
        sub=user, email=None, aal="aal2", tenant_id=ids["tenant"], tenant_role=role, raw=raw
    )


@pytest_asyncio.fixture
async def client(engine: AsyncEngine, org: dict[str, str]) -> AsyncIterator[Any]:
    from soren_api.core import db

    monkey = pytest.MonkeyPatch()
    monkey.setattr(db, "get_engine", lambda: engine)
    app = create_app()

    def as_role(user: str, role: str) -> None:
        app.dependency_overrides[get_claims] = lambda: claims_of(org, user, role)

    app.dependency_overrides[get_claims] = lambda: claims_of(org, org["manager"], "admin")
    yield SimpleClient(app, org, as_role)
    monkey.undo()


class SimpleClient:
    """The ASGI client with the role switch of the tests."""

    def __init__(self, app: Any, ids: dict[str, str], as_role: Any) -> None:
        self.app = app
        self.ids = ids
        self.as_role = as_role
        self.headers = {"authorization": "Bearer jwt"}

    def role(self, user: str, role: str) -> Any:
        self.as_role(user, role)
        return self

    async def get(self, path: str) -> Any:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://api.test",
            headers=self.headers,
        ) as client:
            return await client.get(path)

    async def put(self, path: str, json_body: dict[str, Any]) -> Any:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://api.test",
            headers=self.headers,
        ) as client:
            return await client.put(path, json=json_body)

    async def delete(self, path: str) -> Any:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://api.test",
            headers=self.headers,
        ) as client:
            return await client.delete(path)


@pytest.mark.asyncio
async def test_settings_read_with_defaults_and_only_collected_signals(client: Any) -> None:
    c = client.role(client.ids["viewer"], "viewer")
    answer = await c.get(f"/api/v1/integrations/{client.ids['integration']}/signal-settings")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    # Without a gcp_monitoring connector: no connector state and empty items (section 7.1).
    assert body["connector"] is None
    assert body["items"] == []


@pytest.mark.asyncio
async def test_manager_changes_a_threshold_and_viewer_is_refused(client: Any) -> None:
    ids = client.ids
    await insert_connector(client)
    c = client.role(ids["manager"], "admin")
    put = await c.put(
        f"/api/v1/integrations/{ids['integration']}/signal-settings/latency",
        {"enabled": True, "params": {"p95_ms": 5000}},
    )
    assert put.status_code == 200, put.text
    body = put.json()
    assert body["kind"] == "latency"
    assert body["enabled"] is True
    assert body["customized"] is True
    assert body["params"]["p95_ms"] == 5000
    assert body["params"]["minutes"] == 10  # the default stays
    assert body["defaults"]["p95_ms"] == 2000
    # The viewer reads but does not write.
    v = client.role(ids["viewer"], "viewer")
    read = await v.get(f"/api/v1/integrations/{ids['integration']}/signal-settings")
    item = next(i for i in read.json()["items"] if i["kind"] == "latency")
    assert item["customized"] is True
    denied = await v.put(
        f"/api/v1/integrations/{ids['integration']}/signal-settings/latency",
        {"enabled": True, "params": {"p95_ms": 9000}},
    )
    assert denied.status_code == 403
    # DELETE brings the default back, and is idempotent.
    first = await c.delete(f"/api/v1/integrations/{ids['integration']}/signal-settings/latency")
    second = await c.delete(f"/api/v1/integrations/{ids['integration']}/signal-settings/latency")
    assert (first.status_code, second.status_code) == (204, 204)
    read = await v.get(f"/api/v1/integrations/{ids['integration']}/signal-settings")
    item = next(i for i in read.json()["items"] if i["kind"] == "latency")
    assert item["customized"] is False
    assert item["params"]["p95_ms"] == 2000


async def insert_connector(client: SimpleClient) -> None:
    from soren_api.core import db

    engine = db.get_engine()
    await run(
        engine,
        "insert into soren.connectors (id, tenant_id, integration_id, provider, name, status,"
        " checkpoint) values (:c, cast(:t as uuid), cast(:i as uuid), 'gcp_monitoring',"
        " 'Monitoring', 'active', cast(:cp as jsonb))",
        c=str(uuid4()),
        t=client.ids["tenant"],
        i=client.ids["integration"],
        cp=json.dumps({"until": NOW.isoformat().replace("+00:00", "Z")}),
    )


@pytest.mark.asyncio
async def test_out_of_range_and_volume_rules_come_back_with_the_field(client: Any) -> None:
    ids = client.ids
    await insert_connector(client)
    c = client.role(ids["manager"], "admin")
    base = f"/api/v1/integrations/{ids['integration']}/signal-settings"
    # p95_ms above the accepted range: 422 with the field.
    over = await c.put(f"{base}/latency", {"enabled": True, "params": {"p95_ms": 900000}})
    assert over.status_code == 422, over.text
    assert over.json()["field"] == "p95_ms"
    # A parameter the signal does not accept.
    stranger = await c.put(f"{base}/latency", {"enabled": True, "params": {"count": 3}})
    assert stranger.status_code == 422
    assert stranger.json()["field"] == "count"
    # Volume without any limit cannot be enabled.
    empty = await c.put(f"{base}/volume", {"enabled": True, "params": {}})
    assert empty.status_code == 422
    assert empty.json()["field"] == "params"
    # With both limits, minimum below maximum is required; the range is 1 to 100000.
    inverted = await c.put(
        f"{base}/volume",
        {"enabled": True, "params": {"min_requests": 100, "max_requests": 10}},
    )
    assert inverted.status_code == 422
    assert inverted.json()["field"] == "min_requests"
    good = await c.put(
        f"{base}/volume",
        {"enabled": True, "params": {"min_requests": 10, "max_requests": 100000}},
    )
    assert good.status_code == 200, good.text
    assert good.json()["params"] == {
        "min_requests": 10.0,
        "max_requests": 100000.0,
        "minutes": 10.0,
    }
