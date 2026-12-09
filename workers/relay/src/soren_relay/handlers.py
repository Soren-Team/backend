"""Rodada do relay, chamada pelo agendador a cada minuto (POST /relay)."""

import os
from functools import lru_cache
from typing import Any

from fastapi import APIRouter
from soren_db import platform_role, supavisor_engine
from soren_observability.health import evaluate
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from soren_relay.publisher import Publisher
from soren_relay.rabbit import RabbitPublisher, Topology
from soren_relay.relay import FOLLOW_SECONDS, drain


@lru_cache
def engine() -> AsyncEngine:
    return supavisor_engine(os.environ["SUPABASE_DB_URL"])


@lru_cache
def publisher() -> Publisher:
    """O broker é o RabbitMQ do Railway (ADR-0024), declarado por quem conecta."""
    return RabbitPublisher(os.environ["AMQP_URL"], Topology())


router = APIRouter()


# Disparado pelo agendador: sempre 200, a próxima rodada retoma o que faltou.
@router.post("/relay")
async def relay() -> dict[str, int]:
    stats = await drain(engine(), publisher(), follow=FOLLOW_SECONDS)
    return {"published": stats.published, "failed": stats.failed}


# Status interno para os operadores da plataforma (#34), fora da API dos tenants: o relay só
# atende na rede privada do Railway (nenhum domínio público). Só números de todas as Organizações
# juntas; os limites são os dos alertas.
@router.get("/admin/health")
async def admin_health() -> dict[str, Any]:
    async with engine().begin() as connection:
        await platform_role(connection)
        measures = await connection.scalar(
            text(
                # A CPU do Supabase vem da última leitura da Metrics API (até 5 min atrás).
                "select soren.platform_health() || coalesce((select jsonb_strip_nulls("
                " jsonb_build_object("
                " 'supabase_cpu_utilization', details -> 'supabase_cpu_utilization',"
                " 'supabase_disk_utilization', details -> 'supabase_disk_utilization'))"
                " from soren.platform_jobs where name = 'supabase_metrics'"
                " and last_success_at > now() - interval '5 minutes'), '{}')"
            )
        )
    return evaluate(dict(measures or {}))
