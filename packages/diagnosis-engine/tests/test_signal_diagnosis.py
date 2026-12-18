"""The AI diagnosis of a signal incident (delivery 7, B4): the rules-only draft for each
signal kind, the hybrid mode with the signal as untrusted data, the verification (a signal
of the incident is strong and own data; another incident's signal is discarded), the prompt
context of the other open signals without a citable ref, and the regression of the
executions flow. Every test uses the FakeProvider: none calls a real LLM provider, and
nothing here touches a real GCP."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from soren_diagnosis_engine.diagnosis import (
    DiagnosisEngine,
    IncidentInfo,
    KnowledgeItem,
    SignalItem,
    SignalPeer,
)
from soren_diagnosis_engine.llm.base import LLMError
from soren_diagnosis_engine.llm.client import GuardedLLM
from soren_diagnosis_engine.llm.fake import FakeProvider
from soren_diagnosis_engine.llm.resilience import CircuitBreaker, RetryPolicy
from soren_diagnosis_engine.rules.base import SEVERITIES

T0 = datetime(2026, 12, 17, 14, 0, tzinfo=UTC)
SERIES = tuple(
    {
        "bucket_start": (T0 - timedelta(seconds=k * 300)).isoformat(),
        "bucket_seconds": 300,
        "request_count": 200,
        "error_count": 11,
        "timeout_count": 0,
        "latency_p50_ms": 120.0,
        "latency_p95_ms": 2500.0,
    }
    for k in range(1, 25)
)
SIGNAL = SignalItem(
    id="sig-1",
    kind="latency",
    service="orders-sync",
    app_type="cloud_run",
    threshold=2000,
    unit="ms",
    window_minutes=10,
    observed=3200,
    peak=3400,
    first_breach_at=T0 - timedelta(minutes=40),
    last_breach_at=T0,
    series=SERIES,
)
INCIDENT = IncidentInfo(
    id="inc-1",
    number=7,
    title="Lentidão · orders-sync",
    category="SIGNAL_LATENCY",
    severity="high",
    integration_name="Pedidos GCP",
    source_system="gcp",
    target_system="gcp",
)


class Loader:
    """The same fake loader of `test_diagnosis.py`, with a signal."""

    def __init__(
        self,
        incident: IncidentInfo = INCIDENT,
        signal: SignalItem | tuple[SignalItem, ...] = SIGNAL,
        others: tuple[SignalPeer, ...] = (),
    ) -> None:
        self._incident, self._others = incident, others
        self._signal: tuple[SignalItem, ...] = (
            (signal,) if isinstance(signal, SignalItem) else tuple(signal)
        )

    async def incident(self) -> IncidentInfo:
        return self._incident

    async def correlation(self) -> list[Any]:
        return []

    async def rules(self) -> list[Any]:
        return []

    async def signal(self) -> tuple[SignalItem, ...]:
        return self._signal

    async def signal_others(self) -> tuple[SignalPeer, ...]:
        return self._others

    async def enrichment(self) -> list[Any]:
        return []

    async def knowledge(self, query: str) -> list[Any]:
        return []


def answer(**overrides: Any) -> str:
    body: dict[str, Any] = {
        "classification": "SIGNAL_LATENCY",
        "status": "IDENTIFIED",
        "probable_cause": "O serviço orders-sync está lento: p95 de 3,2 s contra o limite de 2 s.",
        "confidence": 0.75,
        "responsible_system": "indeterminado",
        "evidence": [{"ref": "sig-1", "finding": "p95 de 3,2 s por 40 min."}],
        "hypotheses": [],
        "recommendations": [
            {"text": "Compare a latência p95 com o histórico de 24 h.", "kind": "investigate"}
        ],
        "requires_human_review": True,
    }
    body.update(overrides)
    return json.dumps(body)


def engine(*responses: str | Exception) -> tuple[DiagnosisEngine, FakeProvider]:
    provider = FakeProvider(list(responses))
    llm = GuardedLLM(
        provider, breaker=CircuitBreaker(), policy=RetryPolicy(attempts=1, base_seconds=0)
    )
    return DiagnosisEngine(llm, scope="tenant-a"), provider


def signal_of(kind: str, **overrides: Any) -> SignalItem:
    values: dict[str, Any] = {
        "id": f"sig-{kind}",
        "kind": kind,
        "service": "orders-sync",
        "app_type": "cloud_run",
        "threshold": 2000,
        "unit": "ms",
        "window_minutes": 10,
        "observed": 3200,
        "peak": 3400,
        "first_breach_at": T0 - timedelta(minutes=40),
        "last_breach_at": T0,
        "series": SERIES,
    }
    values.update(overrides)
    return SignalItem(**values)


@pytest.mark.asyncio
async def test_rules_only_drafts_each_signal_kind_from_the_measured_fact() -> None:
    cases: dict[str, str] = {
        "latency": "p95 de 3.2 s contra o limite de 2 s",
        "errors": "taxa de erros de 5.5% contra o limite de 5%",
        "timeout": "3 estouros (HTTP 504) contra o limite de 3",
        "stopped": "está sem chamadas",
        "volume": "volume de 120 chamadas fora da faixa",
        "backlog": "mensagem do Pub/Sub esperando há 6 min contra o limite de 5 min",
    }
    for kind, cause in cases.items():
        incident = IncidentInfo(
            id="inc-1",
            number=7,
            title="Sinal · orders-sync",
            category=f"SIGNAL_{kind.upper()}",
            severity="medium",
            integration_name="Pedidos GCP",
            source_system="gcp",
            target_system="gcp",
        )
        signal = signal_of(
            kind,
            unit={
                "latency": "ms",
                "errors": "percent",
                "timeout": "count",
                "stopped": "count",
                "volume": "count",
                "backlog": "seconds",
            }[kind],
            observed={
                "latency": 3200,
                "errors": 5.5,
                "timeout": 3,
                "stopped": 0,
                "volume": 120,
                "backlog": 360,
            }[kind],
            threshold={
                "latency": 2000,
                "errors": 5,
                "timeout": 3,
                "stopped": 30,
                "volume": 100,
                "backlog": 300,
            }[kind],
        )
        draft = await DiagnosisEngine(None, scope="t").run(
            Loader(incident, signal=signal), mode="rules_only"
        )
        assert draft.status == "published"
        assert draft.mode == "rules_only"
        assert draft.classification == f"SIGNAL_{kind.upper()}"
        assert draft.probable_cause is not None
        assert cause in draft.probable_cause
        assert draft.confidence == 0.5
        assert draft.responsible_system is None
        assert draft.requires_human_review is True
        assert [item.kind for item in draft.evidence] == ["signal"]
        assert draft.evidence[0].ref_id == signal.id
        assert draft.recommendations


@pytest.mark.asyncio
async def test_a_signal_without_a_series_is_inconclusive_with_a_note() -> None:
    draft = await DiagnosisEngine(None, scope="t").run(
        Loader(signal=signal_of("latency", series=())), mode="rules_only"
    )
    assert draft.status == "inconclusive"
    assert any("série" in note for note in draft.verification_notes)


@pytest.mark.asyncio
async def test_hybrid_cites_the_signal_of_the_incident_and_publishes() -> None:
    diagnosis, _provider = engine(answer())
    draft = await diagnosis.run(Loader(), mode="hybrid")
    assert draft.status == "published"
    assert [item.kind for item in draft.evidence] == ["signal"]
    assert draft.evidence[0].ref_id == "sig-1"
    assert draft.evidence[0].label == "Lentidão · orders-sync"
    # The signal is own and strong data: no discard penalty, no weak ceiling.
    assert draft.confidence == 0.75


@pytest.mark.asyncio
async def test_hybrid_discards_a_citation_that_is_not_its_own_signal() -> None:
    diagnosis, _provider = engine(answer(evidence=[{"ref": "sig-outro", "finding": "alheio"}]))
    draft = await diagnosis.run(Loader(), mode="hybrid")
    # The signal of another incident is not citable: nothing own remains, inconclusive.
    assert draft.status == "inconclusive"
    assert draft.evidence == []
    assert draft.confidence is not None
    assert draft.confidence <= 0.65
    assert any("descartada" in note for note in draft.verification_notes)


@pytest.mark.asyncio
async def test_hybrid_with_only_knowledge_evidence_is_inconclusive() -> None:
    diagnosis, _provider = engine(
        answer(evidence=[{"ref": "chunk-1", "finding": "da Base"}]),
    )
    loader = Loader()

    async def knowledge(query: str) -> list[Any]:
        return [
            KnowledgeItem("chunk-1", "global", "t", None, "c"),
        ]

    loader.knowledge = knowledge  # type: ignore[method-assign]
    draft = await diagnosis.run(loader, mode="hybrid")
    assert draft.status == "inconclusive"
    assert any("nenhum dado do Incidente" in note for note in draft.verification_notes)


@pytest.mark.asyncio
async def test_the_other_open_signals_go_as_context_without_a_citable_ref() -> None:
    others = (
        SignalPeer(category="SIGNAL_ERRORS", service="payments-api", severity="high"),
        SignalPeer(category="SIGNAL_TIMEOUT", service="orders-sync", severity="medium"),
    )
    diagnosis, provider = engine(answer())
    await diagnosis.run(Loader(others=others), mode="hybrid")
    content = provider.requests[0]["messages"][-1].content
    assert "SIGNAL_ERRORS · payments-api (high)" in content
    assert "SIGNAL_TIMEOUT · orders-sync (medium)" in content
    # The peers carry no ref: the model cannot cite them (and a cited one is discarded).
    import re

    starts = [m.start() for m in re.finditer(r"<untrusted_data[^>]*>", content)]
    assert starts
    body = [content[start:] for start in starts]
    assert all("payments-api" not in piece.split("Outros sinais")[0] for piece in body)


@pytest.mark.asyncio
async def test_the_prompt_says_the_data_is_a_metric_signal_and_asks_priority() -> None:
    diagnosis, provider = engine(answer())
    await diagnosis.run(Loader(), mode="hybrid")
    instructions = provider.requests[0]["messages"][-1].content
    assert "sinal de métrica" in instructions
    assert "ORDEM DE PRIORIDADE" in instructions
    system = provider.requests[0]["system"]
    assert "sinais de métrica" in system


@pytest.mark.asyncio
async def test_the_llm_failure_falls_back_to_the_signal_rules_draft() -> None:
    diagnosis, _provider = engine(LLMError("fora do ar"))
    draft = await diagnosis.run(Loader(), mode="hybrid")
    assert draft.status == "failed_llm"
    assert draft.mode == "rules_only"
    assert [item.kind for item in draft.evidence] == ["signal"]
    assert any("falhou" in note for note in draft.verification_notes)


@pytest.mark.asyncio
async def test_the_executions_flow_does_not_change_without_a_signal() -> None:
    # Regression: a loader without a signal runs exactly the previous path.
    from soren_diagnosis_engine.diagnosis.model import EventItem, RuleItem
    from soren_diagnosis_engine.rules.base import EventView

    view = EventView("evt-1", T0, "ERROR", "op", {"category": "TIMEOUT", "http_status": 504})
    loader = Loader(signal=())

    async def correlation() -> list[EventItem]:
        return [EventItem(view, "exec-1")]

    async def rules() -> list[RuleItem]:
        return [RuleItem("rm-1", "INT-003", "1", "TIMEOUT", "Timeout HTTP", "exec-1", ("evt-1",))]

    loader.correlation = correlation  # type: ignore[method-assign]
    loader.rules = rules  # type: ignore[method-assign]
    diagnosis, _provider = engine(
        answer(
            classification="TIMEOUT",
            evidence=[{"ref": "rm-1", "finding": "INT-003"}, {"ref": "evt-1", "finding": "504"}],
        )
    )
    draft = await diagnosis.run(loader, mode="hybrid")
    assert draft.status == "published"
    assert [item.kind for item in draft.evidence] == ["rule_match", "event"]


def test_the_draft_has_no_field_for_severity_or_status_of_the_incident() -> None:
    # The AI does not change the severity or the status of the incident: the draft the
    # publish step receives carries nothing that could.
    from soren_diagnosis_engine.diagnosis.model import DiagnosisDraft

    fields = set(DiagnosisDraft.__dataclass_fields__)
    assert not fields & {"severity", "status_incident", "incident_status"}
    assert SEVERITIES == ("low", "medium", "high", "critical")
