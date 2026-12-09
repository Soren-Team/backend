"""Pipeline contra um Postgres real. Roda só com INTEGRATION_DB_URL, no job de E2E do CI."""

import hashlib
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from soren_ingestion.pipeline import ObjectStore, process_import
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

URL = os.environ.get("INTEGRATION_DB_URL")
pytestmark = pytest.mark.skipif(URL is None, reason="sem INTEGRATION_DB_URL")
FIXTURES = Path(__file__).parent / "fixtures"
MASTER = b"chave-mestre-de-teste-com-32-bytes!!"

NDJSON = (
    b'{"timestamp": "2026-11-02T14:05:00Z", "operation": "BAPI_SALESORDER", "level": "E",'
    b' "message": "Timeout", "Authorization": "Bearer 9f8e7d6c5b4a39281706f5e4d3c2b1a0",'
    b' "cliente": "ana.souza@acme.com.br"}\n'
    b'{"timestamp": "2026-11-02T14:05:00Z", "operation": "BAPI_SALESORDER", "level": "E",'
    b' "message": "Timeout", "Authorization": "Bearer 9f8e7d6c5b4a39281706f5e4d3c2b1a0",'
    b' "cliente": "ana.souza@acme.com.br"}\n'
    b'{"operation": "sem data"}\n'
    b"nao-e-json\n"
    b'{"timestamp": "2026-10-15T09:00:00Z", "operation": "BAPI_CUSTOMER", "level": "S"}\n'
)


class MemoryStore(ObjectStore):
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects

    async def read(self, path: str) -> bytes | None:
        return self.objects.get(path)


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    assert URL is not None
    created = create_async_engine(
        URL.replace("postgresql://", "postgresql+asyncpg://", 1), poolclass=NullPool
    )
    yield created
    await created.dispose()


async def scalar(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with engine.begin() as connection:
        return await connection.scalar(text(sql), params)


async def row(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with engine.begin() as connection:
        return (await connection.execute(text(sql), params)).mappings().one()


@pytest_asyncio.fixture
async def tenant(engine: AsyncEngine) -> AsyncIterator[dict[str, str]]:
    ids = {"tenant": str(uuid4()), "integration": str(uuid4())}
    async with engine.begin() as connection:
        await connection.execute(
            text("insert into public.organizations (id, name, slug) values (:t, 'T', :s)"),
            {"t": ids["tenant"], "s": f"t-{ids['tenant'][:30]}"},
        )
        await connection.execute(
            text("insert into soren.tenants (id) values (:t)"), {"t": ids["tenant"]}
        )
        await connection.execute(
            text(
                "insert into soren.integrations"
                " (id, tenant_id, name, source_system, target_system, environment)"
                " values (:i, :t, 'Pedidos', 'salesforce', 'sap', 'prd')"
            ),
            {"i": ids["integration"], "t": ids["tenant"]},
        )
    yield ids
    async with engine.begin() as connection:
        for table in (
            "events",
            "outbox_messages",
            "ingestion_batches",
            "ingestion_tokens",
            "imports",
            "raw_log_objects",
            "integrations",
        ):
            await connection.execute(
                text(f"delete from soren.{table} where tenant_id = :t"),  # noqa: S608
                {"t": ids["tenant"]},
            )
        await connection.execute(
            text("delete from soren.tenants where id = :t"), {"t": ids["tenant"]}
        )
        await connection.execute(
            text("delete from public.organizations where id = :t"), {"t": ids["tenant"]}
        )


async def uploaded_import(
    engine: AsyncEngine, ids: dict[str, str], data: bytes, file_format: str = "ndjson"
) -> tuple[str, str]:
    import_id, raw_id = str(uuid4()), str(uuid4())
    path = f"{ids['tenant']}/imports/{import_id}/upload.{file_format}"
    sha = hashlib.sha256(data).hexdigest()
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "insert into soren.raw_log_objects"
                " (id, tenant_id, storage_path, sha256, size_bytes, source)"
                " values (:r, :t, :p, :s, :n, 'import')"
            ),
            {"r": raw_id, "t": ids["tenant"], "p": path, "s": sha, "n": len(data)},
        )
        await connection.execute(
            text(
                "insert into soren.imports (id, tenant_id, integration_id, raw_log_object_id,"
                " filename, size_bytes, sha256, format, status)"
                " values (:i, :t, :g, :r, 'f', :n, :s, :f, 'uploaded')"
            ),
            {
                "i": import_id,
                "t": ids["tenant"],
                "g": ids["integration"],
                "r": raw_id,
                "n": len(data),
                "s": sha,
                "f": file_format,
            },
        )
    return import_id, path


async def run(engine: AsyncEngine, import_id: str, path: str, data: bytes) -> str:
    return await process_import({"import_id": import_id}, engine, MemoryStore({path: data}), MASTER)


@pytest.mark.asyncio
async def test_importacao_vira_eventos_sanitizados_com_rejeicoes_e_contadores(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    import_id, path = await uploaded_import(engine, tenant, NDJSON)
    assert await run(engine, import_id, path, NDJSON) == "done"

    result = await row(
        engine,
        "select status, total_lines, accepted, rejected, duplicates, secrets_removed"
        " from soren.imports where id = :i",
        i=import_id,
    )
    assert dict(result) == {
        "status": "done",
        "total_lines": 5,
        "accepted": 2,
        "rejected": 2,
        "duplicates": 1,
        "secrets_removed": 4,
    }
    reasons = await scalar(
        engine,
        "select string_agg(line_number || ':' || reason, ' | ' order by line_number)"
        " from soren.import_rejections where import_id = :i",
        i=import_id,
    )
    assert reasons == "3:linha sem data (timestamp) | 4:JSON inválido"

    stored = await scalar(
        engine,
        "select string_agg(attributes::text || error::text, '')"
        " from soren.events where tenant_id = :t",
        t=tenant["tenant"],
    )
    assert "ana.souza" not in stored
    assert "9f8e7d6c" not in stored
    assert "[REMOVIDO:email]" in stored
    partitions = await scalar(
        engine,
        "select count(*) from pg_inherits where inhparent = 'soren.events'::regclass"
        " and inhrelid::regclass::text in ('soren.events_2026_10', 'soren.events_2026_11')",
    )
    assert partitions == 2
    outbox = await scalar(
        engine,
        "select count(*) from soren.outbox_messages where topic = 'correlation.requested'"
        " and payload ->> 'import_id' = :i",
        i=import_id,
    )
    assert outbox == 1


@pytest.mark.asyncio
async def test_reentrega_e_queda_no_meio_nao_duplicam(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    import_id, path = await uploaded_import(engine, tenant, NDJSON)
    assert await run(engine, import_id, path, NDJSON) == "done"
    # Mensagem reentregue depois do commit: nada a fazer.
    assert await run(engine, import_id, path, NDJSON) == "ignored"
    # Worker caiu depois de gravar e antes do ack: a Importação ficou em processing.
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "update soren.imports set status = 'processing',"
                " processing_started_at = now() - interval '1 hour' where id = :i"
            ),
            {"i": import_id},
        )
    assert await run(engine, import_id, path, NDJSON) == "done"

    events = await scalar(
        engine, "select count(*) from soren.events where tenant_id = :t", t=tenant["tenant"]
    )
    assert events == 2
    accepted = await scalar(engine, "select accepted from soren.imports where id = :i", i=import_id)
    assert accepted == 2
    rejections = await scalar(
        engine, "select count(*) from soren.import_rejections where import_id = :i", i=import_id
    )
    assert rejections == 2


@pytest.mark.asyncio
async def test_mesmos_eventos_em_outro_arquivo_contam_como_duplicados(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    first, first_path = await uploaded_import(engine, tenant, NDJSON)
    await run(engine, first, first_path, NDJSON)
    again = NDJSON + b"\n"
    second, second_path = await uploaded_import(engine, tenant, again)
    await run(engine, second, second_path, again)
    result = await row(
        engine, "select accepted, duplicates from soren.imports where id = :i", i=second
    )
    assert dict(result) == {"accepted": 0, "duplicates": 3}


@pytest.mark.asyncio
async def test_arquivo_diferente_do_enviado_falha_sem_gravar(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    import_id, path = await uploaded_import(engine, tenant, NDJSON)
    assert await run(engine, import_id, path, b'{"adulterado": true}\n') == "failed"
    result = await row(engine, "select status, error from soren.imports where id = :i", i=import_id)
    assert dict(result) == {"status": "failed", "error": "Arquivo diferente do que foi enviado"}


@pytest.mark.asyncio
async def test_csv_latin1(engine: AsyncEngine, tenant: dict[str, str]) -> None:
    data = (FIXTURES / "bapi-errors-latin1.csv").read_bytes()
    import_id, path = await uploaded_import(engine, tenant, data, "csv")
    assert await run(engine, import_id, path, data) == "done"
    result = await row(
        engine,
        "select severity, error ->> 'message' as message, operation from soren.events"
        " where raw_log_object_id = (select raw_log_object_id from soren.imports where id = :i)",
        i=import_id,
    )
    assert dict(result) == {
        "severity": "ERROR",
        "message": "Pedido não encontrado",
        "operation": "BAPI_SALESORDER",
    }


@pytest.mark.asyncio
async def test_data_numerica_que_passa_no_luhn_nao_vira_cartao(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    data = b"ts;data_hora;docnum;mensagem\n1793628300005;x;20261102140500;ok\n"
    data += b";20261102140500;1;ok\n"
    import_id, path = await uploaded_import(engine, tenant, data, "csv")
    assert await run(engine, import_id, path, data) == "done"
    result = await row(
        engine, "select accepted, rejected from soren.imports where id = :i", i=import_id
    )
    assert dict(result) == {"accepted": 2, "rejected": 0}
    execution = await scalar(
        engine,
        "select string_agg(execution_id, ',' order by execution_id) from soren.events"
        " where raw_log_object_id = (select raw_log_object_id from soren.imports where id = :i)",
        i=import_id,
    )
    assert execution == "1,20261102140500"


@pytest.mark.asyncio
async def test_segunda_entrega_durante_o_processamento_espera_a_vez(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    from soren_ingestion.pipeline import BusyError, claim

    import_id, path = await uploaded_import(engine, tenant, NDJSON)
    assert await claim(engine, import_id) is not None
    with pytest.raises(BusyError):
        await run(engine, import_id, path, NDJSON)
    # Prazo vencido (worker morto): a próxima entrega assume.
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "update soren.imports set processing_started_at = now() - interval '1 hour'"
                " where id = :i"
            ),
            {"i": import_id},
        )
    assert await run(engine, import_id, path, NDJSON) == "done"


@pytest.mark.asyncio
async def test_erro_inesperado_encerra_a_importacao_como_falha(
    engine: AsyncEngine, tenant: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import soren_ingestion.pipeline as pipeline

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(pipeline, "to_event", broken)
    import_id, path = await uploaded_import(engine, tenant, NDJSON)
    assert await run(engine, import_id, path, NDJSON) == "failed"
    result = await row(engine, "select status, error from soren.imports where id = :i", i=import_id)
    assert dict(result) == {
        "status": "failed",
        "error": "Erro inesperado ao processar o arquivo. Importe de novo.",
    }


def api_event(event_id: str, **overrides: Any) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "event_id": event_id,
        "integration_id": "",
        "timestamp": "2026-11-02T14:05:00Z",
        "source": {"provider": "sap", "service": "PI"},
        "operation": "BAPI_SALESORDER",
        "severity": "ERROR",
        "error": {"category": "TIMEOUT", "message": "cliente ana.souza@acme.com.br sem resposta"},
        **overrides,
    }


async def api_batch(engine: AsyncEngine, ids: dict[str, str], events: list[dict[str, Any]]) -> str:
    import json

    batch_id = str(uuid4())
    for event in events:
        event["integration_id"] = ids["integration"]
    async with engine.begin() as connection:
        token_id = await connection.scalar(
            text(
                "insert into soren.ingestion_tokens"
                " (tenant_id, name, integration_id, token_hash, prefix)"
                " values (:t, 'SAP PI', :i, :h, 'soren_ing_xx') returning id"
            ),
            {"t": ids["tenant"], "i": ids["integration"], "h": uuid4().hex * 2},
        )
        await connection.execute(
            text(
                "insert into soren.ingestion_batches"
                " (id, tenant_id, integration_id, token_id, events, event_count)"
                " values (:b, :t, :i, :k, cast(:e as jsonb), :n)"
            ),
            {
                "b": batch_id,
                "t": ids["tenant"],
                "i": ids["integration"],
                "k": token_id,
                "e": json.dumps(events),
                "n": len(events),
            },
        )
    return batch_id


@pytest.mark.asyncio
async def test_mesmo_lote_da_api_tres_vezes_grava_uma_copia_de_cada_evento(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    from soren_ingestion.pipeline import process_batch

    first = "0190f3a1-7b2c-7d4e-8f00-123456789abc"
    second = "0190f3a1-7b2c-7d4e-8f00-123456789abd"
    for _ in range(3):
        batch_id = await api_batch(engine, tenant, [api_event(first), api_event(second)])
        assert await process_batch({"batch_id": batch_id}, engine, MASTER) == "done"
    assert await process_batch({"batch_id": batch_id}, engine, MASTER) == "ignored"

    events = await scalar(
        engine, "select count(*) from soren.events where tenant_id = :t", t=tenant["tenant"]
    )
    assert events == 2
    stored = await scalar(
        engine,
        "select string_agg(error ->> 'message', '') from soren.events where tenant_id = :t",
        t=tenant["tenant"],
    )
    assert "ana.souza" not in stored
    outbox = await scalar(
        engine,
        "select count(*) from soren.outbox_messages where topic = 'correlation.requested'"
        " and payload ->> 'batch_id' = :b",
        b=batch_id,
    )
    assert outbox == 1


@pytest.mark.asyncio
async def test_lote_da_api_com_fuso_na_virada_do_mes_e_id_repetido_nao_cai(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    from soren_ingestion.pipeline import process_batch

    events = [
        # 30/11 23:30 em São Paulo já é dezembro em UTC: precisa da partição de dezembro.
        api_event("0190f3a1-7b2c-7d4e-8f00-000000000001", timestamp="2026-11-30T23:30:00-03:00"),
        # Mesmo event_id e data, outra fonte: colide na chave primária, não no dedup_key.
        api_event(
            "0190f3a1-7b2c-7d4e-8f00-000000000001",
            timestamp="2026-11-30T23:30:00-03:00",
            source={"provider": "salesforce", "service": "x"},
        ),
        api_event(
            "0190f3a1-7b2c-7d4e-8f00-000000000002",
            execution_id="pedido de ana.souza@acme.com.br",
            source={"provider": "sap", "service": "PI", "resource": "cpf 529.982.247-25"},
        ),
    ]
    batch_id = await api_batch(engine, tenant, events)
    assert await process_batch({"batch_id": batch_id}, engine, MASTER) == "done"
    stored = await scalar(
        engine,
        "select string_agg(coalesce(execution_id, '') || (source ->> 'resource'), '')"
        " from soren.events where tenant_id = :t",
        t=tenant["tenant"],
    )
    assert "ana.souza" not in (stored or "")
    assert "529.982" not in (stored or "")
    december = await scalar(
        engine,
        "select count(*) from soren.events where tenant_id = :t and timestamp >= '2026-12-01Z'",
        t=tenant["tenant"],
    )
    assert december == 1


@pytest.mark.asyncio
async def test_lote_com_erro_permanente_fica_registrado(
    engine: AsyncEngine, tenant: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import soren_ingestion.pipeline as pipeline

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(pipeline, "event_row", broken)
    batch_id = await api_batch(engine, tenant, [api_event("0190f3a1-7b2c-7d4e-8f00-000000000003")])
    assert await pipeline.process_batch({"batch_id": batch_id}, engine, MASTER) == "failed"
    result = await row(
        engine,
        "select failed_at is not null as failed, error from soren.ingestion_batches where id = :b",
        b=batch_id,
    )
    assert dict(result) == {"failed": True, "error": "Erro inesperado ao processar o lote."}
    assert await pipeline.process_batch({"batch_id": batch_id}, engine, MASTER) == "ignored"


# --- Mapeamento de colunas por Integração (#11). ---

EXPORT_CSV = (
    b"Quando;Tipo;Rotina;Texto da mensagem;Cliente\n"
    b"02.11.2026 14:05:00;E;BAPI_SALESORDER;Timeout no SAP;ACME\n"
    b"02.11.2026 14:06:00;S;BAPI_SALESORDER;Pedido criado;ACME\n"
)


@pytest.mark.asyncio
async def test_csv_com_nomes_proprios_entra_pelo_mapeamento_da_integracao(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    # Sem mapeamento, nenhuma coluna é reconhecida como data: tudo rejeitado.
    import_id, path = await uploaded_import(engine, tenant, EXPORT_CSV, "csv")
    assert await run(engine, import_id, path, EXPORT_CSV) == "done"
    assert (
        await scalar(engine, "select accepted from soren.imports where id = :i", i=import_id) == 0
    )

    async with engine.begin() as connection:
        await connection.execute(
            text(
                "insert into soren.import_mappings (tenant_id, integration_id, columns)"
                " values (:t, :g, cast(:c as jsonb))"
            ),
            {
                "t": tenant["tenant"],
                "g": tenant["integration"],
                "c": json.dumps(
                    {
                        "timestamp": "Quando",
                        "severity": "Tipo",
                        "operation": "Rotina",
                        "message": "Texto da mensagem",
                    }
                ),
            },
        )
    try:
        second = EXPORT_CSV + b"02.11.2026 14:07:00;E;BAPI_CUSTOMER;Bloqueado;ACME\n"
        import_id, path = await uploaded_import(engine, tenant, second, "csv")
        assert await run(engine, import_id, path, second) == "done"
        assert (
            await scalar(engine, "select accepted from soren.imports where id = :i", i=import_id)
            == 3
        )
        stored = await row(
            engine,
            "select operation, error ->> 'message' as message, attributes ->> 'cliente' as client"
            " from soren.events where tenant_id = :t and severity = 'ERROR'"
            " order by timestamp limit 1",
            t=tenant["tenant"],
        )
        assert dict(stored) == {
            "operation": "BAPI_SALESORDER",
            "message": "Timeout no SAP",
            "client": "ACME",
        }
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                text("delete from soren.import_mappings where tenant_id = :t"),
                {"t": tenant["tenant"]},
            )


# --- Regras de Sanitização da Organização (#13). ---

RULES_NDJSON = (
    b'{"timestamp": "2026-11-02T14:05:00Z", "operation": "BAPI_SALESORDER", "level": "E",'
    b' "message": "Matricula MAT-123456 sem acesso ao host 10.0.0.12 nem a 200.160.2.3"}\n'
)


async def set_rules(engine: AsyncEngine, tenant_id: str, patterns: str, private: bool) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "insert into soren.sanitization_rules"
                " (tenant_id, extra_patterns, allow_private_ips) values (:t, cast(:p as jsonb), :a)"
            ),
            {"t": tenant_id, "p": patterns, "a": private},
        )


async def clear_rules(engine: AsyncEngine, tenant_id: str) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            text("delete from soren.sanitization_rules where tenant_id = :t"), {"t": tenant_id}
        )


@pytest.mark.asyncio
async def test_importacao_aplica_os_padroes_e_a_liberacao_de_ip_da_organizacao(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    await set_rules(engine, tenant["tenant"], '{"matricula": "MAT-[0-9]{6}"}', True)
    try:
        import_id, path = await uploaded_import(engine, tenant, RULES_NDJSON)
        assert await run(engine, import_id, path, RULES_NDJSON) == "done"
        message = await scalar(
            engine,
            "select error ->> 'message' from soren.events where tenant_id = :t",
            t=tenant["tenant"],
        )
        # O padrão da Organização sai; o IP interno fica (liberado); o público continua saindo.
        assert "MAT-123456" not in message
        assert "[REMOVIDO:matricula]" in message
        assert "10.0.0.12" in message
        assert "200.160.2.3" not in message
    finally:
        await clear_rules(engine, tenant["tenant"])


@pytest.mark.asyncio
async def test_lote_da_api_aplica_as_regras_e_padrao_ruim_nao_para_a_ingestao(
    engine: AsyncEngine, tenant: dict[str, str]
) -> None:
    from soren_ingestion.pipeline import process_batch

    # Um padrão que não compila (gravado por fora da API) é ignorado; o outro vale.
    await set_rules(
        engine, tenant["tenant"], '{"ruim": "([a-z", "matricula": "MAT-[0-9]{6}"}', False
    )
    try:
        event = api_event(
            "0190f3a1-7b2c-7d4e-8f00-123456789aff",
            error={"category": "AUTH", "message": "MAT-654321 bloqueada no host 10.0.0.12"},
        )
        batch_id = await api_batch(engine, tenant, [event])
        assert await process_batch({"batch_id": batch_id}, engine, MASTER) == "done"
        message = await scalar(
            engine,
            "select error ->> 'message' from soren.events where tenant_id = :t",
            t=tenant["tenant"],
        )
        assert "MAT-654321" not in message
        assert "10.0.0.12" not in message
    finally:
        await clear_rules(engine, tenant["tenant"])
