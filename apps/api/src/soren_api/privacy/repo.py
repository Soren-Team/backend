"""Retenção e LGPD dentro de `tenant_tx`; as funções do banco conferem Papel e MFA."""

import json

from soren_diagnosis_engine.llm.registry import EMBEDDING_MODELS
from sqlalchemy import text

from soren_api.core.auth import Claims
from soren_api.core.db import translated_tx
from soren_api.core.errors import ApiError
from soren_api.privacy.schemas import (
    AiCheck,
    Deletion,
    DeletionRequest,
    PrivacySettings,
    Reindex,
    Retention,
    RetentionChange,
    SanitizationRules,
    SubjectEvents,
)

CLASSES = ("raw_logs", "events", "incidents", "audit")
ERRORS = {
    "42501": lambda: ApiError(403, "forbidden", "Seu Papel não permite esta ação."),
    "DR040": lambda: ApiError(422, "retention_out_of_bounds", "Retenção fora dos limites."),
    "DR041": lambda: ApiError(
        422, "confirmation_mismatch", "Digite o identificador (slug) da Organização para confirmar."
    ),
    "22023": lambda: ApiError(422, "validation_error", "Valor inválido."),
    "DR090": lambda: ApiError(
        422, "dedicated_by_contract", "O perfil dedicado é contratado com a plataforma."
    ),
}


class PrivacyRepository:
    async def settings(self, claims: Claims) -> PrivacySettings:
        async with translated_tx(claims, ERRORS) as connection:
            tenant = (
                await connection.execute(
                    text(
                        "select llm_enabled, llm_provider, ai_profile, ai_project,"
                        " deletion_requested_at, deletion_scheduled_for from soren.tenants"
                        " where id = (select soren.current_tenant_id())"
                    )
                )
            ).one()
            check = (
                (
                    await connection.execute(
                        text(
                            "select checked_at, ok, in_region, hosts, region, detail"
                            " from soren.ai_profile_status() where checked_at is not null"
                        )
                    )
                )
                .mappings()
                .first()
            )
            model = EMBEDDING_MODELS[tenant.llm_provider]
            counts = (
                await connection.execute(
                    text(
                        "select count(*) as total,"
                        " count(*) filter (where embedding_model = :m) as current"
                        " from soren.knowledge_documents where status = 'ready'"
                    ),
                    {"m": model},
                )
            ).one()
            retention = []
            for data_class in CLASSES:
                row = (
                    await connection.execute(
                        text(
                            "select soren.my_retention(:c) as days, b.default_days,"
                            " b.min_days, b.max_days"
                            " from soren.retention_bounds(:c) b"
                        ),
                        {"c": data_class},
                    )
                ).one()
                retention.append(
                    Retention.model_validate({"data_class": data_class, **row._mapping})
                )
        deletion = (
            Deletion(
                requested_at=tenant.deletion_requested_at,
                scheduled_for=tenant.deletion_scheduled_for,
            )
            if tenant.deletion_requested_at
            else None
        )
        return PrivacySettings(
            retention=retention,
            llm_enabled=tenant.llm_enabled,
            llm_provider=tenant.llm_provider,
            ai_profile=tenant.ai_profile,
            ai_project=tenant.ai_project,
            ai_check=AiCheck.model_validate(dict(check)) if check else None,
            # Envio ao LLM desligado ou perfil local (sem índice vetorial): nada é reindexado; os
            # documentos ficam só com o texto.
            reindex=Reindex(model=model, total=counts.total, current=counts.current)
            if tenant.llm_enabled and model is not None
            else Reindex(model=model or "texto", total=0, current=0),
            deletion=deletion,
        )

    async def set_retention(self, claims: Claims, change: RetentionChange) -> None:
        async with translated_tx(claims, ERRORS) as connection:
            await connection.execute(
                text("select soren.set_retention_policy(:c, :d)"),
                {"c": change.data_class, "d": change.days},
            )

    async def set_ai_profile(self, claims: Claims, profile: str) -> None:
        """Só o Owner com MFA (o banco confere). Os documentos da Base vão para o reindex na
        varredura de hora em hora; a busca usa o índice antigo permitido até lá."""
        async with translated_tx(claims, ERRORS) as connection:
            await connection.execute(text("select soren.set_ai_profile(:p)"), {"p": profile})

    async def sanitization(self, claims: Claims) -> SanitizationRules:
        async with translated_tx(claims, ERRORS) as connection:
            row = (
                (
                    await connection.execute(
                        text(
                            "select extra_patterns, detect_ips, allow_private_ips"
                            " from soren.sanitization_rules"
                        )
                    )
                )
                .mappings()
                .first()
            )
        return SanitizationRules.model_validate(dict(row)) if row else SanitizationRules()

    async def set_sanitization(self, claims: Claims, rules: SanitizationRules) -> None:
        async with translated_tx(claims, ERRORS) as connection:
            await connection.execute(
                text("select soren.set_sanitization_rules(cast(:p as jsonb), :d, :a)"),
                {
                    "p": json.dumps(rules.extra_patterns),
                    "d": rules.detect_ips,
                    "a": rules.allow_private_ips,
                },
            )

    async def set_llm(self, claims: Claims, enabled: bool) -> None:
        async with translated_tx(claims, ERRORS) as connection:
            await connection.execute(text("select soren.set_llm_enabled(:e)"), {"e": enabled})

    async def request_deletion(self, claims: Claims, request: DeletionRequest) -> None:
        async with translated_tx(claims, ERRORS) as connection:
            await connection.execute(
                text("select soren.request_tenant_deletion(:c)"), {"c": request.confirmation}
            )

    async def cancel_deletion(self, claims: Claims) -> None:
        async with translated_tx(claims, ERRORS) as connection:
            await connection.execute(text("select soren.cancel_tenant_deletion()"))

    async def find_subject(self, claims: Claims, reference: str) -> SubjectEvents:
        async with translated_tx(claims, ERRORS) as connection:
            row = (
                await connection.execute(
                    text("select events, first_seen, last_seen from soren.find_subject_events(:r)"),
                    {"r": reference},
                )
            ).one()
        return SubjectEvents.model_validate(dict(row._mapping))

    async def erase_subject(self, claims: Claims, reference: str) -> int:
        async with translated_tx(claims, ERRORS) as connection:
            removed = await connection.scalar(
                text("select soren.erase_subject_events(:r)"), {"r": reference}
            )
        return int(removed or 0)


def get_privacy_repository() -> PrivacyRepository:
    return PrivacyRepository()
