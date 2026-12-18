"""Incidentes dentro de `tenant_tx`: leitura pelo RLS; mudanças e comentários pelas funções do
banco, que conferem Analyst ou acima na tabela e validam a transição de status."""

import json
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import RowMapping

from soren_api.core.auth import Claims
from soren_api.core.db import translated_tx
from soren_api.core.errors import ApiError
from soren_api.core.pagination import decode_cursor, encode_cursor
from soren_api.incidents.schemas import (
    Comment,
    HistoryEntry,
    IncidentChange,
    IncidentDetail,
    IncidentExecution,
    IncidentPage,
    IncidentSearch,
    IncidentSummary,
    NewComment,
    RuleEvidence,
    SignalPoint,
    SignalSnapshot,
)

NUMBER = re.compile(r"^(?:inc-?)?0*(\d{1,9})$", re.IGNORECASE)


async def has_origin(connection: Any, table: str, column: str) -> bool:
    """Se a entrega-6 já está no banco (Supabase #197): a coluna `origin` de `incidents` e a
    tabela `incident_signals` chegam com ela; sem elas, o Incidente é só de Execuções. Estas
    consultas ao catálogo saem quando a migration alcançar a baseline."""
    found = await connection.scalar(
        text(
            "select 1 from information_schema.columns"
            " where table_schema = 'soren' and table_name = :t and column_name = :c"
        ),
        {"t": table, "c": column},
    )
    return found is not None


async def signal_of(connection: Any, target: str) -> SignalSnapshot | None:
    """O retrato do sinal de um Incidente de sinal; None sem tabela ou sem linha."""
    if not await has_origin(connection, "incident_signals", "id"):
        return None
    row = (
        (
            await connection.execute(
                text(
                    "select signal_kind, app_type, service, window_minutes, threshold::float,"
                    " unit, observed::float, peak::float, first_breach_at, last_breach_at, series"
                    " from soren.incident_signals where incident_id = cast(:n as uuid)"
                ),
                {"n": target},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    series = row["series"] or []
    return SignalSnapshot(
        kind=row["signal_kind"],
        app_type=row["app_type"],
        service=row["service"],
        window_minutes=row["window_minutes"],
        threshold=row["threshold"],
        unit=row["unit"],
        observed=row["observed"],
        peak=row["peak"],
        first_breach_at=row["first_breach_at"],
        last_breach_at=row["last_breach_at"],
        series=[SignalPoint.model_validate(point) for point in series],
    )


def not_found() -> ApiError:
    return ApiError(404, "not_found", "Incidente não encontrado.")


ERRORS = {
    "P0002": not_found,
    "42501": lambda: ApiError(403, "forbidden", "Seu Papel não permite esta ação."),
    "DR010": lambda: ApiError(409, "invalid_transition", "Essa mudança de status não é permitida."),
    "DR011": lambda: ApiError(
        422, "invalid_assignee", "O responsável não é membro da Organização."
    ),
    "23514": lambda: ApiError(422, "validation_error", "Os dados enviados são inválidos."),
}

COLUMNS = (
    "n.id::text as id, n.number, n.title, n.category, n.severity, n.status, n.rule_code,"
    " n.rule_version, n.integration_id::text as integration_id, i.name as integration_name,"
    " i.environment, n.first_seen_at, n.last_seen_at, n.execution_count,"
    " n.assignee_id::text as assignee_id, n.resolved_at"
)
FROM = (
    " from soren.incidents n"
    " join soren.integrations i on i.tenant_id = n.tenant_id and i.id = n.integration_id"
)
SUMMARY = COLUMNS + FROM


def filters(query: IncidentSearch, reference: str | None) -> tuple[list[str], dict[str, Any]]:
    """Condições comuns à lista e às contagens (sem o status, que é o eixo dos chips)."""
    conditions: list[str] = []
    params: dict[str, Any] = {}
    if query.severity:
        conditions.append("n.severity = any(cast(:severity as text[]))")
        params["severity"] = list(query.severity)
    if query.category:
        conditions.append("n.category = :category")
        params["category"] = query.category
    if query.integration_id:
        conditions.append("n.integration_id = cast(:integration as uuid)")
        params["integration"] = str(query.integration_id)
    if query.environment:
        conditions.append("i.environment = :environment")
        params["environment"] = query.environment
    if query.assignee_id:
        conditions.append("n.assignee_id = cast(:assignee as uuid)")
        params["assignee"] = str(query.assignee_id)
    if query.since:
        conditions.append("n.last_seen_at >= :since")
        params["since"] = query.since
    if query.until:
        conditions.append("n.first_seen_at <= :until")
        params["until"] = query.until
    if query.q:
        term = query.q.strip()
        # Pelas Execuções do Incidente: execution_id, trace_id ou Referência (já em HMAC).
        keys = [
            "x.correlation_keys @> cast(:by_execution as jsonb)",
            "x.correlation_keys @> cast(:by_trace as jsonb)",
        ]
        params["by_execution"] = json.dumps({"execution_id": [term]})
        params["by_trace"] = json.dumps({"trace_id": [term]})
        if reference:
            keys.append("x.correlation_keys @> cast(:by_reference as jsonb)")
            params["by_reference"] = json.dumps({"business_reference": [reference]})
        matches = " or ".join(keys)
        found = [
            "exists (select 1 from soren.incident_executions ie"  # noqa: S608
            " join soren.executions x"
            "  on x.tenant_id = ie.tenant_id and x.id = ie.execution_id"
            " where ie.tenant_id = n.tenant_id and ie.incident_id = n.id"
            f" and ({matches}))"
        ]
        # "142" pode ser o INC-0142 ou um pedido curto: vale qualquer um dos dois.
        if (number := NUMBER.match(term)) is not None:
            found.append("n.number = :number")
            params["number"] = int(number.group(1))
        conditions.append(f"({' or '.join(found)})")
    return conditions, params


def where(conditions: list[str]) -> str:
    return f" where {' and '.join(conditions)}" if conditions else ""


class IncidentRepository:
    async def search(
        self, claims: Claims, query: IncidentSearch, reference: str | None
    ) -> IncidentPage:
        common, params = filters(query, reference)
        origin = ""
        listed = list(common)
        if query.status:
            listed.append("n.status = any(cast(:status as text[]))")
            params["status"] = list(query.status)
        if query.cursor:
            moment, target = decode_cursor(query.cursor)
            listed.append(
                "(n.last_seen_at, n.id)"
                " < (cast(:cursor_at as timestamptz), cast(:cursor_id as uuid))"
            )
            params["cursor_at"] = moment
            params["cursor_id"] = target
        params["limit"] = query.limit + 1
        async with translated_tx(claims, ERRORS) as connection:
            if await has_origin(connection, "incidents", "origin"):
                origin = ", n.origin"
            rows = [
                IncidentSummary.model_validate(dict(row))
                for row in (
                    await connection.execute(
                        text(
                            f"select {SUMMARY}{origin}{where(listed)}"
                            " order by n.last_seen_at desc, n.id desc limit :limit"
                        ),
                        params,
                    )
                ).mappings()
            ]
            # Os chips só usam as contagens da primeira página.
            counts = (
                {}
                if query.cursor
                else {
                    row.status: row.total
                    for row in await connection.execute(
                        text(
                            "select n.status, count(*) as total from soren.incidents n"  # noqa: S608
                            " join soren.integrations i"
                            "  on i.tenant_id = n.tenant_id and i.id = n.integration_id"
                            f"{where(common)} group by n.status"
                        ),
                        params,
                    )
                }
            )
        items = rows[: query.limit]
        more = len(rows) > query.limit
        return IncidentPage(
            items=items,
            next_cursor=encode_cursor(items[-1].last_seen_at, items[-1].id) if more else None,
            counts=counts,
        )

    async def detail(self, claims: Claims, target: str) -> IncidentDetail:
        async with translated_tx(claims, ERRORS) as connection:
            origin = ", n.origin" if await has_origin(connection, "incidents", "origin") else ""
            row: RowMapping | None = (
                (
                    await connection.execute(
                        text(
                            f"select {COLUMNS}{origin}, n.resolution_note{FROM}"
                            " where n.id = cast(:n as uuid)"
                        ),
                        {"n": target},
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise not_found()
            executions = [
                IncidentExecution.model_validate(dict(item))
                for item in (
                    await connection.execute(
                        text(
                            "select x.id::text as id, x.status, x.first_event_at, x.duration_ms,"
                            " x.event_count, x.correlation_keys"
                            " from soren.incident_executions ie join soren.executions x"
                            " on x.tenant_id = ie.tenant_id and x.id = ie.execution_id"
                            " where ie.incident_id = cast(:n as uuid)"
                            " order by x.first_event_at desc limit 50"
                        ),
                        {"n": target},
                    )
                ).mappings()
            ]
            evidence = [
                RuleEvidence.model_validate(dict(item))
                for item in (
                    await connection.execute(
                        text(
                            "select m.execution_id::text as execution_id, m.rule_code,"
                            " m.rule_version, d.category, d.description,"
                            " m.matched_event_ids::text[] as matched_event_ids"
                            " from soren.incident_executions ie join soren.rule_matches m"
                            " on m.tenant_id = ie.tenant_id and m.execution_id = ie.execution_id"
                            " join soren.rule_definitions d"
                            " on d.code = m.rule_code and d.version = m.rule_version"
                            " where ie.incident_id = cast(:n as uuid)"
                            " order by m.created_at desc, m.rule_code limit 50"
                        ),
                        {"n": target},
                    )
                ).mappings()
            ]
            history = [
                HistoryEntry.model_validate(dict(item))
                for item in (
                    await connection.execute(
                        text(
                            "select action, from_value, to_value, note,"
                            " actor_id::text as actor_id, created_at"
                            " from soren.incident_history where incident_id = cast(:n as uuid)"
                            " order by created_at"
                        ),
                        {"n": target},
                    )
                ).mappings()
            ]
            # Documento da Base criado a partir deste Incidente (#26) e se ele pode ser promovido,
            # pela mesma regra de soren.promote_incident_to_knowledge: resolvido, e a versão
            # mais nova publicada aceita ou corrigida.
            knowledge = (
                await connection.execute(
                    text(
                        "select (select k.id::text from soren.knowledge_documents k"
                        " where k.incident_id = i.id and k.source = 'incident') as document,"
                        " i.status = 'resolved' and exists (select 1"
                        " from soren.diagnosis_feedback f"
                        " where f.diagnosis_id = (select d.id from soren.diagnoses d"
                        " where d.incident_id = i.id"
                        " and d.status in ('published', 'inconclusive', 'failed_llm')"
                        " order by d.version desc limit 1)"
                        " and f.verdict in ('accepted', 'corrected')) as reviewed"
                        " from soren.incidents i where i.id = cast(:n as uuid)"
                    ),
                    {"n": target},
                )
            ).one()
            signal = await signal_of(connection, target)
        return IncidentDetail.model_validate(
            {
                **dict(row),
                "executions": executions,
                "evidence": evidence,
                "history": history,
                "knowledge_document_id": knowledge.document,
                "promotable": knowledge.document is None and bool(knowledge.reviewed),
                "signal": signal,
            }
        )

    async def update(self, claims: Claims, target: str, change: IncidentChange) -> IncidentDetail:
        async with translated_tx(claims, ERRORS) as connection:
            await connection.execute(
                text(
                    "select soren.update_incident(cast(:n as uuid), :s, :v,"
                    " cast(:a as uuid), :set_a, :note)"
                ),
                {
                    "n": target,
                    "s": change.status,
                    "v": change.severity,
                    "a": str(change.assignee_id) if change.assignee_id else None,
                    "set_a": "assignee_id" in change.model_fields_set,
                    "note": change.resolution_note,
                },
            )
        return await self.detail(claims, target)

    async def comments(self, claims: Claims, target: str) -> list[Comment]:
        async with translated_tx(claims, ERRORS) as connection:
            exists = await connection.scalar(
                text("select 1 from soren.incidents where id = cast(:n as uuid)"), {"n": target}
            )
            if not exists:
                raise not_found()
            result = await connection.execute(
                text(
                    "select id::text, author_id::text as author_id, external_author, body_md,"
                    " mentions::text[] as mentions, created_at from soren.incident_comments"
                    " where incident_id = cast(:n as uuid) order by created_at"
                ),
                {"n": target},
            )
            return [Comment.model_validate(dict(row)) for row in result.mappings()]

    async def comment(self, claims: Claims, target: str, new: NewComment) -> Comment:
        async with translated_tx(claims, ERRORS) as connection:
            created = await connection.scalar(
                text(
                    "select soren.add_incident_comment(cast(:n as uuid), :b,"
                    " cast(:m as uuid[]))::text"
                ),
                {"n": target, "b": new.body_md, "m": [str(user) for user in new.mentions]},
            )
            row = (
                (
                    await connection.execute(
                        text(
                            "select id::text, author_id::text as author_id, body_md,"
                            " mentions::text[] as mentions, created_at"
                            " from soren.incident_comments where id = cast(:c as uuid)"
                        ),
                        {"c": created},
                    )
                )
                .mappings()
                .one()
            )
        return Comment.model_validate(dict(row))


def get_incident_repository() -> IncidentRepository:
    return IncidentRepository()
