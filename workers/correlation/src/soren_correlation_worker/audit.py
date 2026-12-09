"""Job diário da Trilha de auditoria (#28): copia login, logout e MFA do Supabase Auth para as
Organizações de cada Usuário e cria as partições mensais dos próximos meses."""

from datetime import UTC, date, datetime, timedelta

from soren_db import platform_role
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

# Primeira rodada (ou depois de uma parada longa): não vai mais longe que isto.
LOOKBACK = timedelta(days=2)
MONTHS_AHEAD = 2


def next_months(today: date, count: int = MONTHS_AHEAD) -> list[date]:
    months, current = [], today.replace(day=1)
    for _ in range(count + 1):
        months.append(current)
        current = (current + timedelta(days=32)).replace(day=1)
    return months


async def import_auth_events(engine: AsyncEngine, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    # Uma transação curta por partição: criar trava a tabela-mãe, e a importação não espera nisso.
    for month in next_months(now.date()):
        async with engine.begin() as connection:
            await platform_role(connection)
            await connection.execute(text("select soren.ensure_audit_partition(:m)"), {"m": month})
    async with engine.begin() as connection:
        await platform_role(connection)
        # O índice parcial dos eventos `auth.%` responde sem varrer a trilha.
        last = await connection.scalar(
            text("select max(occurred_at) from soren.audit_logs where action like 'auth.%'")
        )
        since = max(last, now - LOOKBACK) if last else now - LOOKBACK
        imported = await connection.scalar(
            text("select soren.import_auth_events(:since)"), {"since": since}
        )
    return int(imported or 0)
