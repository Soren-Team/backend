"""Rotas do Diagnóstico (ticket #24). Pedir é assíncrono: `202` com o Diagnóstico na fila, e o
progresso (`stage`) chega pelo Realtime (ADR-0005). Todo Papel lê; Analyst ou acima pede; Owner
ou Admin liga o Diagnóstico automático de Incidente crítico."""

import hashlib
import json
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, status

from soren_api.core.auth import Claims, require_manager, require_role
from soren_api.core.idempotency import Idempotent, IdempotentRoute
from soren_api.core.permissions import CONFIGURE_DIAGNOSIS, OPERATE, VIEW
from soren_api.core.rate_limit import rate_limit
from soren_api.diagnoses.repo import DiagnosisRepository, get_diagnosis_repository
from soren_api.diagnoses.schemas import (
    DiagnosisDetail,
    DiagnosisQueued,
    DiagnosisRequest,
    DiagnosisSettings,
    DiagnosisSummary,
    Feedback,
    FeedbackRequest,
    Promoted,
)

router = APIRouter(
    prefix="/api/v1",
    tags=["diagnoses"],
    route_class=IdempotentRoute,
    dependencies=[Depends(rate_limit)],
)

Viewer = Annotated[Claims, Depends(require_role(*VIEW))]
Operator = Annotated[Claims, Depends(require_role(*OPERATE))]
Manager = Annotated[Claims, Depends(require_manager(*CONFIGURE_DIAGNOSIS))]
Repository = Annotated[DiagnosisRepository, Depends(get_diagnosis_repository)]


@router.post(
    "/incidents/{incident}/diagnoses",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DiagnosisQueued,
)
async def request_diagnosis(
    incident: UUID,
    body: DiagnosisRequest,
    claims: Operator,
    repository: Repository,
    _: Idempotent,
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=255)] = None,
) -> DiagnosisQueued:
    # A mesma requisição é o mesmo Diagnóstico também no banco (`processing_key`), não só na
    # resposta gravada por 24 h: o hash junta Usuário, Incidente, corpo e chave (tamanho fixo).
    return await repository.request(
        claims,
        str(incident),
        body,
        processing_key(claims, str(incident), body, idempotency_key or str(uuid4())),
    )


def processing_key(claims: Claims, incident: str, body: DiagnosisRequest, key: str) -> str:
    material = json.dumps(
        [claims.sub, incident, body.mode, body.include_knowledge_base, key], separators=(",", ":")
    )
    return f"req:{hashlib.sha256(material.encode()).hexdigest()}"


@router.get("/incidents/{incident}/diagnoses", response_model=list[DiagnosisSummary])
async def list_diagnoses(
    incident: UUID, claims: Viewer, repository: Repository
) -> list[DiagnosisSummary]:
    return await repository.for_incident(claims, str(incident))


@router.get("/diagnoses/{target}", response_model=DiagnosisDetail)
async def get_diagnosis(target: UUID, claims: Viewer, repository: Repository) -> DiagnosisDetail:
    return await repository.detail(claims, str(target))


@router.post(
    "/diagnoses/{target}/feedback", status_code=status.HTTP_201_CREATED, response_model=Feedback
)
async def review_diagnosis(
    target: UUID, body: FeedbackRequest, claims: Operator, repository: Repository, _: Idempotent
) -> Feedback:
    """Um feedback por revisor por versão, auditado com o veredito e a versão."""
    return await repository.review(claims, str(target), body)


# Incidente resolvido, com o Diagnóstico aceito ou corrigido, vira documento da Base.
@router.post(
    "/incidents/{incident}/knowledge", status_code=status.HTTP_201_CREATED, response_model=Promoted
)
async def promote_incident(
    incident: UUID, claims: Operator, repository: Repository, _: Idempotent
) -> Promoted:
    return Promoted(document_id=await repository.promote(claims, str(incident)))


@router.get("/settings/diagnosis", response_model=DiagnosisSettings)
async def get_settings(claims: Viewer, repository: Repository) -> DiagnosisSettings:
    return await repository.settings(claims)


@router.put("/settings/diagnosis", response_model=DiagnosisSettings)
async def put_settings(
    new: DiagnosisSettings, claims: Manager, repository: Repository, _: Idempotent
) -> DiagnosisSettings:
    return await repository.update_settings(claims, new)
