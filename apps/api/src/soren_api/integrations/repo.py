"""Acesso a Integrações dentro de `tenant_tx`: o RLS limita à Organização ativa e só deixa
Owner e Admin com MFA escreverem, com o Papel lido da tabela (`soren.is_manager`)."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from soren_diagnosis_engine.signals import (
    COLLECTED,
    DEFAULT_ENABLED,
    DEFAULTS,
    RANGES,
)
from soren_diagnosis_engine.signals import (
    params as effective_params,
)
from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from soren_api.core.auth import Claims
from soren_api.core.db import translated_tx
from soren_api.core.errors import ApiError
from soren_api.integrations.schemas import (
    Integration,
    IntegrationChange,
    NewIntegration,
    SignalConnectorState,
    SignalSettingChange,
    SignalSettingItem,
    SignalSettings,
)

# As colunas são constantes daqui; o `noqa: S608` nas consultas se apoia nisso. `deletable`: sem
# histórico nem configuração ligada (`soren.integration_deletable`); a tela só oferece Excluir aí.
COLUMNS = (
    "id::text, name, description, source_system, target_system, owner_team, environment,"
    " archived_at, created_at, soren.integration_deletable(id) as deletable"
)
# Taxa de erro das últimas 24 h pelas estatísticas por hora (as mesmas do painel): falhas sobre
# o total. Sem Execução no período, nula: 0% passaria a ideia de que está tudo bem.
ERROR_RATE = (
    "(select sum(s.failed)::float8 / nullif(sum(s.total), 0)"
    " from soren.execution_stats_hourly s"
    " where s.tenant_id = i.tenant_id and s.integration_id = i.id"
    " and s.hour >= date_trunc('hour', now() - interval '24 hours')) as error_rate_24h"
)
# Lista fechada: os nomes de coluna entram no SQL, os valores vão sempre como parâmetro.
UPDATABLE = ("name", "description", "source_system", "target_system", "owner_team", "environment")


def integration_exists() -> ApiError:
    return ApiError(
        409, "integration_exists", "Já existe uma Integração com este nome neste Ambiente."
    )


def not_found() -> ApiError:
    return ApiError(404, "not_found", "Integração não encontrada.")


def forbidden() -> ApiError:
    return ApiError(403, "forbidden", "Seu Papel não permite esta ação.")


def integration_archived() -> ApiError:
    return ApiError(409, "integration_archived", "Integração arquivada não muda.")


def integration_in_use() -> ApiError:
    return ApiError(
        409,
        "integration_in_use",
        "A Integração tem histórico (Execuções, Eventos, Incidentes) ou configuração ligada"
        " (Conectores, Agentes, tokens de ingestão, Importações, Regras de alerta): arquive-a.",
    )


ERRORS = {"23505": integration_exists, "42501": forbidden}


async def visible(connection: AsyncConnection, target: str) -> Integration:
    """A linha como o RLS de leitura a mostra; `not_found` se não existe nesta Organização."""
    result = await connection.execute(
        text(f"select {COLUMNS} from soren.integrations where id = cast(:target as uuid)"),  # noqa: S608
        {"target": target},
    )
    row = result.mappings().first()
    if row is None:
        raise not_found()
    return Integration.model_validate(dict(row))


# Um update que não alcançou a linha pode ser falta de Papel (o RLS de escrita lê o Papel da
# tabela, e a claim pode estar atrasada), Integração arquivada ou de outra Organização.
async def missed(connection: AsyncConnection, target: str) -> Integration:
    current = await visible(connection, target)
    if current.archived_at is not None:
        return current
    raise forbidden()


def to_integration(row: RowMapping) -> Integration:
    return Integration.model_validate(dict(row))


# A marca d'água do conector pode ter no máximo esta idade (seção 4.1).
FRESH = timedelta(minutes=15)


def invalid_param(name: str) -> ApiError:
    return ApiError(
        422, "invalid_param", "O valor do parâmetro está fora da faixa aceita.", field=name
    )


def validate_signal(kind: str, change: SignalSettingChange) -> None:
    """As faixas da seção 4.2, com o nome do campo no 422 (a tela marca onde está o erro).
    O banco só garante forma e tamanho; os números são daqui."""
    accepted = RANGES.get(kind)
    if accepted is None:
        raise not_found()
    for name, value in change.params.items():
        if name not in accepted:
            raise ApiError(
                422,
                "invalid_param",
                f"O sinal {kind} não aceita o parâmetro {name}.",
                field=name,
            )
        low, high = accepted[name]
        if not low <= value <= high:
            raise invalid_param(name)
    if kind == "volume":
        minimum = change.params.get("min_requests")
        maximum = change.params.get("max_requests")
        if change.enabled and minimum is None and maximum is None:
            raise ApiError(
                422,
                "missing_range",
                "Volume ligado exige pelo menos um limite (mínimo ou máximo).",
                field="params",
            )
        if minimum is not None and maximum is not None and minimum >= maximum:
            raise ApiError(
                422,
                "invalid_param",
                "O mínimo do volume precisa ser menor que o máximo.",
                field="min_requests",
            )


def item_of(kind: str, row: RowMapping | None) -> SignalSettingItem:
    """O item efetivo de um sinal: a linha de `signal_settings`, ou o padrão do código."""
    defaults = dict(DEFAULTS[kind])
    if row is None:
        return SignalSettingItem(
            kind=kind,
            enabled=DEFAULT_ENABLED[kind],
            customized=False,
            params=dict(defaults),
            defaults=defaults,
        )
    return SignalSettingItem(
        kind=kind,
        enabled=bool(row["enabled"]),
        customized=True,
        params=effective_params(kind, dict(row["params"] or {})),
        defaults=defaults,
    )


async def signal_connector(connection: AsyncConnection, target: str) -> SignalConnectorState | None:
    """O conector `gcp_monitoring` da Integração e se ele está lendo (seção 4.1)."""
    row = (
        await connection.execute(
            text(
                "select id::text, status, last_sync_at, checkpoint from soren.connectors"
                " where integration_id = cast(:target as uuid) and provider = 'gcp_monitoring'"
                " order by created_at limit 1"
            ),
            {"target": target},
        )
    ).mappings()
    found = row.first()
    if found is None:
        return None
    checkpoint = found["checkpoint"] or {}
    raw = checkpoint.get("until") if isinstance(checkpoint, dict) else None
    read_until = None
    if isinstance(raw, str):
        try:
            read_until = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            read_until = None
    reading = (
        found["status"] == "active"
        and read_until is not None
        and (read_until >= datetime.now(UTC) - FRESH)
    )
    return SignalConnectorState(
        id=found["id"],
        status=found["status"],
        last_sync_at=found["last_sync_at"],
        read_until=read_until,
        reading=reading,
    )


async def settings_rows(connection: AsyncConnection, target: str) -> dict[str, RowMapping]:
    """As linhas de `signal_settings` da Integração, por tipo de sinal."""
    rows = await connection.execute(
        text(
            "select signal_kind, enabled, params from soren.signal_settings"
            " where integration_id = cast(:target as uuid)"
        ),
        {"target": target},
    )
    return {row["signal_kind"]: row for row in rows.mappings()}


class IntegrationRepository:
    def __init__(self, engine: AsyncEngine | None = None) -> None:
        self.engine = engine

    async def list(self, claims: Claims, *, include_archived: bool) -> list[Integration]:
        async with translated_tx(claims, ERRORS, self.engine) as connection:
            result = await connection.execute(
                text(
                    f"select {COLUMNS}, {ERROR_RATE} from soren.integrations i"  # noqa: S608
                    " where (:include_archived or archived_at is null)"
                    " order by name, environment"
                ),
                {"include_archived": include_archived},
            )
            return [Integration.model_validate(dict(row)) for row in result.mappings()]

    async def create(self, claims: Claims, new: NewIntegration) -> Integration:
        async with translated_tx(claims, ERRORS, self.engine) as connection:
            result = await connection.execute(
                text(
                    "insert into soren.integrations"  # noqa: S608
                    " (name, description, source_system, target_system, owner_team, environment)"
                    " values (:name, :description, :source_system, :target_system, :owner_team,"
                    f" :environment) returning {COLUMNS}"
                ),
                new.model_dump(),
            )
            row = result.mappings().first()
            if row is None:
                raise forbidden()
            return to_integration(row)

    async def update(self, claims: Claims, target: str, change: IntegrationChange) -> Integration:
        values = {
            key: value
            for key, value in change.model_dump(exclude_unset=True).items()
            if key in UPDATABLE
        }
        assignments = ", ".join(f"{column} = :{column}" for column in values)
        async with translated_tx(claims, ERRORS, self.engine) as connection:
            result = await connection.execute(
                text(
                    f"update soren.integrations set {assignments}"  # noqa: S608
                    f" where id = cast(:target as uuid) returning {COLUMNS}"
                ),
                {**values, "target": target},
            )
            row = result.mappings().first()
            if row is None:
                await missed(connection, target)
                raise integration_archived()
            return to_integration(row)

    # Arquivar de novo devolve a arquivada, com a data original: a operação é idempotente.
    async def archive(self, claims: Claims, target: str) -> Integration:
        async with translated_tx(claims, ERRORS, self.engine) as connection:
            result = await connection.execute(
                text(
                    "update soren.integrations set archived_at = now()"  # noqa: S608
                    f" where id = cast(:target as uuid) returning {COLUMNS}"
                ),
                {"target": target},
            )
            row = result.mappings().first()
            return to_integration(row) if row else await missed(connection, target)

    async def delete(self, claims: Claims, target: str) -> None:
        """Exclusão de verdade, só sem histórico nem configuração ligada: o gatilho do banco
        recusa (23503), e o caminho é arquivar."""
        # Sem o 42501 → `forbidden`: aqui, ele só vem de grant faltando (migração não aplicada),
        # e precisa aparecer como erro, não como falta de Papel. O RLS de quem não pode devolve
        # zero linhas, e a resposta sai de `visible` abaixo.
        errors = {
            **{code: error for code, error in ERRORS.items() if code != "42501"},
            "23503": integration_in_use,
        }
        async with translated_tx(claims, errors, self.engine) as connection:
            deleted = await connection.scalar(
                text(
                    "delete from soren.integrations where id = cast(:target as uuid) returning id"
                ),
                {"target": target},
            )
            if deleted is None:
                # Não alcançou a linha: de outra Organização (404) ou sem o Papel (403).
                await visible(connection, target)
                raise forbidden()


class SignalSettingsRepository:
    """Os limiares por sinal (entrega 8). Leitura para todo Papel; gravação com a mesma
    permissão das Regras de alerta (o RLS de `signal_settings` confere de novo, na tabela)."""

    def __init__(self, engine: AsyncEngine | None = None) -> None:
        self.engine = engine

    async def get(self, claims: Claims, target: str) -> SignalSettings:
        async with translated_tx(claims, ERRORS, self.engine) as connection:
            connector = await signal_connector(connection, target)
            await visible(connection, target)
            rows = (
                await settings_rows(connection, target)
                if connector is not None
                # Sem conector de métricas não há o que configurar: itens vazios (seção 7.1).
                else {}
            )
            return SignalSettings(
                connector=connector,
                items=[item_of(kind, rows.get(kind)) for kind in COLLECTED if kind != "backlog"],
            )

    async def change(
        self, claims: Claims, target: str, kind: str, change: SignalSettingChange
    ) -> SignalSettingItem:
        validate_signal(kind, change)
        errors: dict[str, Callable[[], ApiError]] = {
            **ERRORS,
            "23514": lambda: invalid_setting(kind),
        }
        async with translated_tx(claims, errors, self.engine) as connection:
            await visible(connection, target)
            row = (
                (
                    await connection.execute(
                        text(
                            "insert into soren.signal_settings (tenant_id, integration_id,"
                            " signal_kind, enabled, params)"
                            " values (cast(soren.current_tenant_id() as uuid),"
                            " cast(:target as uuid), :kind, :enabled, cast(:params as jsonb))"
                            " on conflict (integration_id, signal_kind)"
                            " do update set enabled = excluded.enabled, params = excluded.params"
                            " returning enabled, params"
                        ),
                        {
                            "target": target,
                            "kind": kind,
                            "enabled": change.enabled,
                            "params": _json(change.params),
                        },
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                # O RLS de escrita (gestor) não alcançou: sem o Papel, ou integração alheia.
                raise forbidden()
            return SignalSettingItem(
                kind=kind,
                enabled=bool(row["enabled"]),
                customized=True,
                params=effective_params(kind, dict(row["params"] or {})),
                defaults=dict(DEFAULTS[kind]),
            )

    async def reset(self, claims: Claims, target: str, kind: str) -> None:
        """Volta ao padrão do código (204); sem linha, já está no padrão: idempotente."""
        if kind not in DEFAULTS:
            raise not_found()
        async with translated_tx(claims, ERRORS, self.engine) as connection:
            await visible(connection, target)
            await connection.execute(
                text(
                    "delete from soren.signal_settings"
                    " where integration_id = cast(:target as uuid) and signal_kind = :kind"
                ),
                {"target": target, "kind": kind},
            )


def invalid_setting(kind: str) -> ApiError:
    return ApiError(422, "validation_error", f"Configuração do sinal {kind} inválida.")


def _json(params: dict[str, float]) -> str:
    return json.dumps(params)


def get_integration_repository() -> IntegrationRepository:
    return IntegrationRepository()


def get_signal_settings_repository() -> SignalSettingsRepository:
    return SignalSettingsRepository()
