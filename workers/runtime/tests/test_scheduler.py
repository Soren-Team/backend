"""O agendador do Railway tem os jobs que o produto espera, com os horários certos."""

from datetime import UTC, datetime

from soren_worker.scheduler import JOBS, due


def test_cron_dos_jobs() -> None:
    at = datetime(2026, 11, 11, 6, 15, tzinfo=UTC)
    assert due("* * * * *", at)
    assert due("*/5 * * * *", at)
    assert not due("*/10 * * * *", at)
    assert due("15 6 * * *", at)
    assert not due("0 6 * * *", at)


def test_jobs_esperados() -> None:
    """Os jobs do produto (relay, conectores, correlação, notificador, diagnóstico e retenção)."""
    assert {path for _, _, path in JOBS} == {
        "/relay",
        "/schedule",
        "/close",
        "/alerts/scan",
        "/enrichment/expire",
        "/signals/evaluate",
        "/stats",
        "/knowledge/reindex",
        "/retention/run",
        "/ai/verify",
        "/audit/auth-events",
    }
