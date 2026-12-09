"""Drena a outbox: publica as mensagens pendentes e marca `published_at`.

`FOR UPDATE SKIP LOCKED` deixa dois relays rodarem juntos sem publicar a mesma linha. Cada lote
sai numa chamada por tópico, com um cliente HTTP só, e a rodada para antes do prazo do serviço.
O broker é o RabbitMQ (ADR-0024). A entrega é pelo menos uma vez: se o commit falhar depois do
publish, a mensagem sai de novo, e os consumidores são idempotentes.

Só a recusa do broker (tópico sem fila, pedido inválido) conta tentativa. Falha do próprio relay
ou do broker encerra a rodada sem gastar tentativa de ninguém: uma queda de 10 minutos não
abandona as mensagens. Mensagem recusada 10 vezes fica na tabela para investigação.
"""

import asyncio
import json
import logging
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

import httpx
from soren_db import platform_role
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from soren_relay.publisher import Message, Publisher, PublishError

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 10
# Abaixo dos 60 s do serviço e do agendador, com folga para o último lote.
ROUND_SECONDS = 40.0
# Com a outbox vazia, a rodada continua olhando a cada 2 s até o prazo: um alerta gravado no meio
# da rodada sai em segundos, não no minuto seguinte (#41).
FOLLOW_SECONDS = 2.0


@dataclass
class Stats:
    published: int = 0
    failed: int = 0
    stopped: bool = False


async def mark(connection: AsyncConnection, published: list[int], rejected: list[int]) -> None:
    if published:
        await connection.execute(
            text("update soren.outbox_messages set published_at = now() where id = any(:ids)"),
            {"ids": published},
        )
    if rejected:
        await connection.execute(
            text("update soren.outbox_messages set attempts = attempts + 1 where id = any(:ids)"),
            {"ids": rejected},
        )


async def publish_batch(
    client: httpx.AsyncClient, publisher: Publisher, rows: list[Any], stats: Stats
) -> tuple[list[int], list[int]]:
    by_topic: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        by_topic[row.topic].append(row)
    published: list[int] = []
    rejected: list[int] = []
    for topic, items in by_topic.items():
        messages: list[Message] = [
            (
                json.dumps(row.payload).encode(),
                {
                    "tenant_id": row.tenant_id,
                    "outbox_id": str(row.id),
                    # O trace de quem gravou a mensagem continua no worker (#34).
                    **({"traceparent": row.traceparent} if row.traceparent else {}),
                },
            )
            for row in items
        ]
        try:
            await publisher.publish(client, topic, messages)
        except PublishError as exc:
            # Só identificadores e o motivo no log: o payload pode citar dados do cliente.
            logger.warning("outbox: %s (%d mensagens)", exc, len(items))
            if not exc.rejected:
                stats.stopped = True
                break
            if exc.failed is not None:
                rejected.extend(row.id for n, row in enumerate(items) if n in exc.failed)
                published.extend(row.id for n, row in enumerate(items) if n not in exc.failed)
                continue
            rejected.extend(row.id for row in items)
        except Exception:
            logger.exception("outbox: erro inesperado ao publicar em %s", topic)
            stats.stopped = True
            break
        else:
            published.extend(row.id for row in items)
    return published, rejected


async def drain(
    engine: AsyncEngine,
    publisher: Publisher,
    *,
    batch: int = 100,
    seconds: float = ROUND_SECONDS,
    follow: float | None = None,
) -> Stats:
    """Publica o pendente. Com `follow`, em vez de sair quando a outbox esvazia, espera esse
    intervalo e olha de novo, até o prazo da rodada."""
    stats = Stats()
    deadline = time.monotonic() + seconds
    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
        while time.monotonic() < deadline and not stats.stopped:
            async with engine.begin() as connection:
                await platform_role(connection)
                rows = (
                    await connection.execute(
                        text(
                            "select id, tenant_id::text, topic, payload, traceparent"
                            " from soren.outbox_messages"
                            " where published_at is null and attempts < :max"
                            " order by id limit :batch for update skip locked"
                        ),
                        {"max": MAX_ATTEMPTS, "batch": batch},
                    )
                ).all()
                if rows:
                    published, rejected = await publish_batch(client, publisher, list(rows), stats)
                    await mark(connection, published, rejected)
            if rows:
                stats.published += len(published)
                stats.failed += len(rejected)
            if len(rows) < batch:
                if follow is None or time.monotonic() + follow >= deadline:
                    break
                await asyncio.sleep(follow)
    return stats
