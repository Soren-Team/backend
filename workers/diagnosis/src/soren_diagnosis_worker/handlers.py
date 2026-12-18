"""Tópicos do worker de diagnóstico. As dependências saem do ambiente do serviço."""

import os
from collections.abc import Awaitable, Callable, Mapping
from functools import lru_cache
from typing import Any

import httpx
from fastapi import APIRouter
from soren_db import supavisor_engine
from soren_diagnosis_engine.llm.registry import provider_for
from soren_knowledge.storage import KnowledgeStore
from soren_observability.metrics import MonitoringWriter
from sqlalchemy.ext.asyncio import AsyncEngine

from soren_diagnosis_worker.ai_verify import verify_profiles
from soren_diagnosis_worker.backup import GcsTarget, StorageSource, backup_storage
from soren_diagnosis_worker.diagnose import diagnose, expire_enrichment, open_automatic
from soren_diagnosis_worker.evaluate import evaluate_execution
from soren_diagnosis_worker.knowledge import index, reindex_stale
from soren_diagnosis_worker.local_ai import purge_local_requests
from soren_diagnosis_worker.notify import mailer_from_env, notify_threshold
from soren_diagnosis_worker.platform_metrics import push_metrics
from soren_diagnosis_worker.report import generate_report
from soren_diagnosis_worker.retention import SupabaseStorage, run_retention
from soren_diagnosis_worker.signals import evaluate_signals

Handler = Callable[[Mapping[str, Any]], Awaitable[None]]


@lru_cache
def engine() -> AsyncEngine:
    return supavisor_engine(os.environ["SUPABASE_DB_URL"])


@lru_cache
def store() -> KnowledgeStore:
    return KnowledgeStore(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])


async def knowledge_index(payload: Mapping[str, Any]) -> None:
    await index(engine(), payload, store(), provider_for)


@lru_cache
def storage() -> SupabaseStorage:
    return SupabaseStorage(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])


async def report_requested(payload: Mapping[str, Any]) -> None:
    await generate_report(engine(), payload, storage())


async def usage_threshold(payload: Mapping[str, Any]) -> None:
    await notify_threshold(engine(), payload, mailer_from_env())


async def rules_evaluate(payload: Mapping[str, Any]) -> None:
    await evaluate_execution(engine(), payload)


async def diagnosis_requested(payload: Mapping[str, Any]) -> None:
    await diagnose(engine(), payload, provider_for)


async def incident_opened(payload: Mapping[str, Any]) -> None:
    await open_automatic(engine(), payload)


async def no_consumer_yet(payload: Mapping[str, Any]) -> None:
    """`incident.updated` e `diagnosis.published` já saem, mas quem os consome chega com os
    alertas (v0.3). Até lá, confirmar evita reentrega e DLQ."""


TOPICS: dict[str, Handler] = {
    "rules.evaluate": rules_evaluate,
    "knowledge.index": knowledge_index,
    "diagnosis.requested": diagnosis_requested,
    "incident.opened": incident_opened,
    "incident.updated": no_consumer_yet,
    "diagnosis.published": no_consumer_yet,
    "usage.threshold": usage_threshold,
    "report.requested": report_requested,
}

router = APIRouter()


@router.post("/knowledge/reindex")
async def reindex() -> dict[str, int]:
    return {"queued": await reindex_stale(engine(), provider_for)}


# A cada 5 min (agendador): consulta de enriquecimento sem resposta não prende o
# Diagnóstico (#40).
@router.post("/enrichment/expire")
async def enrichment_expire() -> dict[str, int]:
    # Na mesma rodada de 5 min: pedidos ao modelo local esquecidos saem do banco (#46).
    return {
        "resumed": await expire_enrichment(engine()),
        "local_purged": await purge_local_requests(engine()),
    }


# A cada 5 min (agendador): a varredura de sinais abre, atualiza, recupera e reabre
# incidentes de métrica (entrega 6).
@router.post("/signals/evaluate")
async def signals_evaluate() -> dict[str, int]:
    return await evaluate_signals(engine())


# Diário (agendador): o endpoint e a região efetivos de cada perfil de IA em uso (#45).
@router.post("/ai/verify")
async def ai_verify() -> dict[str, Any]:
    return {"checks": await verify_profiles(engine(), provider_for)}


@router.post("/retention/run")
async def retention() -> dict[str, int]:
    return await run_retention(engine(), storage())


@router.post("/backup/storage")
async def storage_backup() -> dict[str, int]:
    # Um cliente HTTP para a rodada inteira (conexões reaproveitadas), fechado no fim.
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
        source = StorageSource(
            os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"], client
        )
        target = GcsTarget(os.environ["BACKUP_BUCKET"], client)
        return await backup_storage(engine(), source, target)


@router.post("/platform/metrics")
async def platform_metrics() -> dict[str, float]:
    """A cada minuto (agendador): medidas da plataforma no Cloud Monitoring (#34)."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
        return await push_metrics(
            engine(),
            MonitoringWriter(os.environ["GCP_PROJECT_ID"], client),
            client,
            os.environ["SUPABASE_URL"],
            os.environ["SUPABASE_SERVICE_ROLE_KEY"],
        )
