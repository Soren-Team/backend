"""The signal incident sweep (delivery 6, B2): every 5 minutes, for each Integration with an
active `gcp_monitoring` connector, read the last 24 h of `soren.service_metrics` per service,
apply the threshold rules of B1, and open, update, recover or reopen one incident per
(Integration, signal, service). Same shape as `evaluate.py`: `platform_role`, one advisory
lock per signature, everything in one transaction.

The golden rule of section 4.1: the signals are only evaluated while the connector is
`active` and its `checkpoint.until` is at most 15 min old. A stale watermark freezes the
signals of the Integration: nothing opens, nothing recovers, and no outage is declared,
because "the service stopped" must never be deduced from a connector that stopped reading.

The evaluation is a state check, not an event: an incident nobody resolves would stay open
forever, so a signal back to normal for 30 min resolves it automatically (RF07)."""

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from soren_db import platform_role
from soren_diagnosis_engine.rules.base import SEVERITIES
from soren_diagnosis_engine.signals import COLLECTED, Breach, breach, severity
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from soren_diagnosis_worker.evaluate import lock

RULE_CODES: dict[str, str] = {
    "latency": "SIG-LATENCY",
    "errors": "SIG-ERRORS",
    "timeout": "SIG-TIMEOUT",
    "stopped": "SIG-STOPPED",
    "volume": "SIG-VOLUME",
    "backlog": "SIG-BACKLOG",
}
RULE_VERSION = "1"
CATEGORIES: dict[str, str] = {
    "latency": "SIGNAL_LATENCY",
    "errors": "SIGNAL_ERRORS",
    "timeout": "SIGNAL_TIMEOUT",
    "stopped": "SIGNAL_STOPPED",
    "volume": "SIGNAL_VOLUME",
    "backlog": "SIGNAL_BACKLOG",
}
# The member turns `stopped` and `volume` on per integration; the rest are on by default.
DEFAULT_ENABLED: dict[str, bool] = {
    "latency": True,
    "errors": True,
    "timeout": True,
    "stopped": False,
    "volume": False,
}
SIGNAL_LABELS: dict[str, str] = {
    "latency": "Lentidão",
    "errors": "Erros 5xx",
    "timeout": "Timeout (504)",
    "stopped": "Serviço parou",
    "volume": "Volume de chamadas",
    "backlog": "Fila do Pub/Sub",
}
# The watermark of the connector may be at most this old (section 4.1).
FRESH = timedelta(minutes=15)
# The condition false for this long resolves the incident (RF07).
RECOVERY = timedelta(minutes=30)
# Resolved less ago than this, with the new violation starting after the resolution, reopens
# the same incident (RF08).
REOPEN = timedelta(hours=24)
POINTS_WINDOW = timedelta(hours=24)
STOPPED_LOOKBACK = timedelta(days=7)
# The series keeps the buckets from 60 min before the first breach (RF12), at most 144.
SERIES_BEFORE = timedelta(minutes=60)
SERIES_POINTS = 144
RESOLUTION_NOTE = "Recuperado automaticamente: o sinal voltou ao normal por 30 min."
COLUMNS = (
    "source",
    "bucket_start",
    "bucket_seconds",
    "request_count",
    "error_count",
    "timeout_count",
    "latency_p50_ms",
    "latency_p95_ms",
    "oldest_unacked_seconds",
)


def watermark(checkpoint: Mapping[str, Any] | None) -> datetime | None:
    """The `until` of the connector checkpoint, or None when it is missing or unreadable."""
    if not checkpoint:
        return None
    raw = checkpoint.get("until")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def fresh(until: datetime | None, now: datetime) -> bool:
    """The connector is reading: its watermark is at most 15 min old (section 4.1)."""
    return until is not None and until >= now - FRESH


def effective(settings: Sequence[Any], kind: str) -> tuple[bool, dict[str, Any] | None]:
    """(enabled, custom) of one signal kind: the row of `signal_settings`, or the module
    defaults when there is no row (a missing row means the code defaults, RF04)."""
    for row in settings:
        if row["signal_kind"] == kind:
            return bool(row["enabled"]), dict(row["params"] or {})
    return DEFAULT_ENABLED[kind], None


def point_rows(rows: Sequence[Any]) -> list[dict[str, Any]]:
    """The metric rows as the plain dicts B1 reads, with the timestamps as ISO strings (the
    database returns datetimes; `found_buckets` keys by `bucket_start`)."""
    return [
        {
            "source": row.source,
            "bucket_start": row.bucket_start.astimezone(UTC).isoformat(),
            "bucket_seconds": row.bucket_seconds,
            "request_count": row.request_count,
            "error_count": row.error_count,
            "timeout_count": row.timeout_count,
            "latency_p50_ms": row.latency_p50_ms,
            "latency_p95_ms": row.latency_p95_ms,
            "oldest_unacked_seconds": row.oldest_unacked_seconds,
        }
        for row in rows
    ]


def series_of(rows: Sequence[Mapping[str, Any]], from_at: datetime) -> list[dict[str, Any]]:
    """The series of the incident (RF12): from 60 min before the first breach until the last
    bucket read, at most the 144 most recent points."""
    kept = [
        {column: row[column] for column in COLUMNS if column != "source"}
        for row in rows
        if datetime.fromisoformat(str(row["bucket_start"])) >= from_at - SERIES_BEFORE
    ]
    return kept[-SERIES_POINTS:]


def title(kind: str, service: str) -> str:
    return f"{SIGNAL_LABELS.get(kind, kind)} · {service}"[:200]


async def outbox(connection: AsyncConnection, tenant: str, topic: str, incident_id: str) -> None:
    """RF10: `{"incident_id": ...}` and no `execution_id`; the `alert.evaluate` trigger of
    the outbox reads `payload || {'source': topic}` and needs nothing else (checked in the
    baseline). An evaluation without a change publishes nothing."""
    await connection.execute(
        text(
            "insert into soren.outbox_messages (tenant_id, topic, payload)"
            " values (cast(:t as uuid), :topic, cast(:p as jsonb))"
        ),
        {"t": tenant, "topic": topic, "p": json.dumps({"incident_id": incident_id})},
    )


async def history(
    connection: AsyncConnection, tenant: str, incident_id: str, action: str, note: str
) -> None:
    from_to = {"resolved": ("open", "resolved"), "reopened": ("resolved", "open")}[action]
    await connection.execute(
        text(
            "insert into soren.incident_history (tenant_id, incident_id, action, from_value,"
            " to_value, note) values (cast(:t as uuid), cast(:i as uuid), :a, :f, :to, :n)"
        ),
        {"t": tenant, "i": incident_id, "a": action, "f": from_to[0], "to": from_to[1], "n": note},
    )


async def save_signal(
    connection: AsyncConnection,
    tenant: str,
    incident_id: str,
    integration_id: str,
    app_type: str,
    service: str,
    found: Breach,
    until: datetime,
    points: Sequence[Mapping[str, Any]],
    first_breach: datetime | None = None,
) -> None:
    """Write the snapshot of the breach (RF12): one row per incident, the series from 60 min
    before the first breach, at most 144 points."""
    streak_start = datetime.fromisoformat(found.streak_start)
    first = min(first_breach, streak_start) if first_breach is not None else streak_start
    await connection.execute(
        text(
            "insert into soren.incident_signals (tenant_id, incident_id, integration_id,"
            " signal_kind, app_type, service, window_minutes, threshold, unit, observed, peak,"
            " first_breach_at, last_breach_at, series)"
            " values (cast(:t as uuid), cast(:i as uuid), cast(:g as uuid), :k, :a, :s, :w,"
            " :th, :u, :o, :p, :fb, :lb, cast(:se as jsonb))"
            " on conflict (incident_id) do update set observed = excluded.observed,"
            " peak = greatest(soren.incident_signals.peak, excluded.peak),"
            " first_breach_at = least(soren.incident_signals.first_breach_at,"
            " excluded.first_breach_at), last_breach_at = excluded.last_breach_at,"
            " series = excluded.series, window_minutes = excluded.window_minutes,"
            " threshold = excluded.threshold"
        ),
        {
            "t": tenant,
            "i": incident_id,
            "g": integration_id,
            "k": found.kind,
            "a": app_type,
            "s": service,
            "w": found.window_minutes,
            "th": found.threshold,
            "u": found.unit,
            "o": found.observed,
            "p": found.observed,
            "fb": first,
            "lb": until,
            "se": json.dumps(series_of(points, first)),
        },
    )


async def open_incidents(
    connection: AsyncConnection, tenant: str, integration_id: str
) -> Sequence[Any]:
    """The open signal incidents of the Integration, with their snapshot, locked."""
    return list(
        await connection.execute(
            text(
                "select i.id::text, i.severity, i.last_seen_at, s.id as signal_id,"
                " s.signal_kind, s.service, s.app_type, s.first_breach_at, s.last_breach_at,"
                " s.peak from soren.incidents i join soren.incident_signals s"
                " on s.tenant_id = i.tenant_id and s.incident_id = i.id"
                " where i.tenant_id = cast(:t as uuid) and i.integration_id = cast(:g as uuid)"
                " and i.origin = 'signal' and i.status in ('open', 'investigating')"
                " for update of i"
            ),
            {"t": tenant, "g": integration_id},
        )
    )


async def resolved_incident(
    connection: AsyncConnection, tenant: str, integration_id: str, kind: str, service: str
) -> Any:
    """The most recent resolved incident with the same signature (RF08), locked."""
    return (
        await connection.execute(
            text(
                "select i.id::text, i.severity, i.resolved_at from soren.incidents i"
                " join soren.incident_signals s on s.tenant_id = i.tenant_id"
                " and s.incident_id = i.id"
                " where i.tenant_id = cast(:t as uuid) and i.integration_id = cast(:g as uuid)"
                " and i.origin = 'signal' and i.status = 'resolved' and i.resolved_at is not null"
                " and s.signal_kind = :k and s.service = :s"
                " order by i.resolved_at desc limit 1 for update of i"
            ),
            {"t": tenant, "g": integration_id, "k": kind, "s": service},
        )
    ).first()


def escalate(row: Mapping[str, Any], found: Breach, environment: str) -> tuple[str, bool]:
    """The severity an open incident takes with a standing breach, and whether it rose
    (RF09, the same rule as `attach`: only up, a manual downgrade is never undone)."""
    computed = severity(found.kind, found.observed, found.threshold, environment, row["severity"])
    return computed, SEVERITIES.index(computed) > SEVERITIES.index(row["severity"])


async def evaluate_connector(
    connection: AsyncConnection, connector: Any, until: datetime
) -> Counter[str]:
    """One Integration with its connector reading: the breaches first (pure), then the
    incident transitions under the locks, all in the caller's transaction."""
    tenant = connector["tenant_id"]
    integration_id = connector["integration_id"]
    environment = connector["environment"]
    counts: Counter[str] = Counter()
    settings = list(
        await connection.execute(
            text(
                "select signal_kind, enabled, params from soren.signal_settings"
                " where tenant_id = cast(:t as uuid) and integration_id = cast(:g as uuid)"
            ),
            {"t": tenant, "g": integration_id},
        )
    )
    rows = await connection.execute(
        text(
            "select service, app_type, bucket_start, bucket_seconds, source, request_count,"
            " error_count, timeout_count, latency_p50_ms, latency_p95_ms,"
            " oldest_unacked_seconds from soren.service_metrics"
            " where tenant_id = cast(:t as uuid) and integration_id = cast(:g as uuid)"
            " and bucket_start >= :since and source = 'monitoring'"
            " order by service, app_type, bucket_start"
        ),
        {"t": tenant, "g": integration_id, "since": until - POINTS_WINDOW},
    )
    services: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        services.setdefault((row.service, row.app_type), []).extend(point_rows([row]))
    # The 7-day proof of life per service (the `stopped` rule needs it; the 24 h points say
    # nothing about a service that stopped two days ago).
    traffic = await connection.execute(
        text(
            "select service, app_type,"
            " max(bucket_start) filter (where request_count > 0) as last_traffic"
            " from soren.service_metrics"
            " where tenant_id = cast(:t as uuid) and integration_id = cast(:g as uuid)"
            " and bucket_start >= :week and source = 'monitoring'"
            " group by service, app_type"
        ),
        {"t": tenant, "g": integration_id, "week": until - STOPPED_LOOKBACK},
    )
    last_traffic = {(row.service, row.app_type): row.last_traffic for row in traffic}
    breaches: list[tuple[str, str, Breach]] = []
    for (service, app_type), points in sorted(services.items()):
        for kind in COLLECTED:
            enabled, custom = effective(settings, kind)
            if not enabled:
                continue
            if kind == "stopped":
                # One synthetic row at the last bucket with calls: the proof of life the
                # rule needs (its streak begins there; the window sum stays zero).
                last = last_traffic.get((service, app_type))
                proof = (
                    [
                        {
                            "source": "monitoring",
                            "bucket_start": last.astimezone(UTC).isoformat(),
                            "request_count": 1,
                        }
                    ]
                    if last is not None
                    else []
                )
                found = breach(proof, kind, custom, until, stopped_enabled=True)
            else:
                found = breach(points, kind, custom, until)
            if found is not None:
                breaches.append((service, app_type, found))
    # One advisory lock per signature, taken before the incident rows (the same order as
    # `evaluate.py`: locks first, `for update` after, no deadlock).
    for service, _, found in breaches:
        await lock(connection, f"soren.signal:{integration_id}:{found.kind}:{service}")
    standing = {(found.kind, service) for service, _, found in breaches}
    open_now = await open_incidents(connection, tenant, integration_id)
    # Recovery (RF07): an open incident whose signal no longer breaches resolves after
    # 30 min without the condition. A frozen Integration never gets here (the caller skips
    # it), so a connector that stopped reading resolves nothing.
    for row in open_now:
        if (row.signal_kind, row.service) in standing:
            continue
        if until - row.last_breach_at >= RECOVERY:
            await connection.execute(
                text(
                    "update soren.incidents set status = 'resolved', resolved_at = :at,"
                    " resolution_note = :note where tenant_id = cast(:t as uuid)"
                    " and id = cast(:i as uuid)"
                ),
                {"t": tenant, "i": row.id, "at": until, "note": RESOLUTION_NOTE},
            )
            await history(connection, tenant, row.id, "resolved", RESOLUTION_NOTE)
            counts["resolved"] += 1
    for service, app_type, found in breaches:
        points = services[(service, app_type)]
        current = next(
            (row for row in open_now if row.signal_kind == found.kind and row.service == service),
            None,
        )
        if current is not None:
            computed, rose = escalate(current, found, environment)
            await connection.execute(
                text(
                    "update soren.incidents set severity = :s,"
                    " last_seen_at = greatest(last_seen_at, :at)"
                    " where tenant_id = cast(:t as uuid) and id = cast(:i as uuid)"
                ),
                {"t": tenant, "i": current.id, "s": computed, "at": until},
            )
            await save_signal(
                connection,
                tenant,
                current.id,
                integration_id,
                app_type,
                service,
                found,
                until,
                points,
                first_breach=current.first_breach_at,
            )
            # Only a severity rise publishes (RF10); an evaluation without a change is mute.
            if rose:
                await outbox(connection, tenant, "incident.updated", current.id)
                counts["escalated"] += 1
            counts["updated"] += 1
            continue
        resolved = await resolved_incident(connection, tenant, integration_id, found.kind, service)
        streak_start = datetime.fromisoformat(found.streak_start)
        if resolved is not None and streak_start <= resolved.resolved_at:
            # Resolved by a person with the violation still up (RF08): it does not reopen
            # and does not open another until the violation ends and starts again.
            continue
        if resolved is not None and streak_start <= resolved.resolved_at + REOPEN:
            computed = severity(
                found.kind, found.observed, found.threshold, environment, resolved.severity
            )
            await connection.execute(
                text(
                    "update soren.incidents set status = 'open', severity = :s,"
                    " first_seen_at = least(first_seen_at, :first),"
                    " last_seen_at = greatest(last_seen_at, :at)"
                    " where tenant_id = cast(:t as uuid) and id = cast(:i as uuid)"
                ),
                {"t": tenant, "i": resolved.id, "s": computed, "first": streak_start, "at": until},
            )
            await history(
                connection,
                tenant,
                resolved.id,
                "reopened",
                "Nova violação do mesmo sinal em até 24 h.",
            )
            await save_signal(
                connection,
                tenant,
                resolved.id,
                integration_id,
                app_type,
                service,
                found,
                until,
                points,
            )
            await outbox(connection, tenant, "incident.updated", resolved.id)
            counts["reopened"] += 1
            continue
        incident = str(
            await connection.scalar(
                text(
                    "insert into soren.incidents (tenant_id, integration_id, title, category,"
                    " severity, rule_code, rule_version, origin, first_seen_at, last_seen_at,"
                    " execution_count) values (cast(:t as uuid), cast(:g as uuid), :title,"
                    " :c, :s, :code, :v, 'signal', :first, :last, 0) returning id::text"
                ),
                {
                    "t": tenant,
                    "g": integration_id,
                    "title": title(found.kind, service),
                    "c": CATEGORIES[found.kind],
                    "s": severity(found.kind, found.observed, found.threshold, environment),
                    "code": RULE_CODES[found.kind],
                    "v": RULE_VERSION,
                    "first": streak_start,
                    "last": until,
                },
            )
        )
        await save_signal(
            connection, tenant, incident, integration_id, app_type, service, found, until, points
        )
        await outbox(connection, tenant, "incident.opened", incident)
        counts["opened"] += 1
    return counts


async def evaluate_signals(engine: AsyncEngine) -> dict[str, int]:
    """The sweep the scheduler calls every 5 minutes. Only connectors `active` with a
    watermark at most 15 min old are evaluated (section 4.1); the rest stay frozen."""
    counts: Counter[str] = Counter()
    now = datetime.now(UTC)
    async with engine.begin() as connection:
        await platform_role(connection)
        connectors = list(
            await connection.execute(
                text(
                    "select c.id::text, c.tenant_id::text, c.integration_id::text, c.checkpoint,"
                    " i.name, i.environment from soren.connectors c"
                    " join soren.integrations i on i.tenant_id = c.tenant_id"
                    " and i.id = c.integration_id"
                    " where c.provider = 'gcp_monitoring' and c.status = 'active'"
                )
            )
        )
    for connector in connectors:
        until = watermark(connector.checkpoint)
        if until is None or not fresh(until, now):
            continue
        async with engine.begin() as connection:
            await platform_role(connection)
            counts.update(await evaluate_connector(connection, connector, until))
    return dict(counts)
