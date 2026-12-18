"""Dados que entram e saem do motor. O worker carrega o contexto (sempre do tenant do Incidente)
pelo `Loader`; o motor não toca no banco."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from soren_diagnosis_engine.rules.base import EventView

Stage = Literal["validation", "correlation", "rules", "knowledge", "llm", "verification"]
Mode = Literal["hybrid", "rules_only"]
Status = Literal["published", "inconclusive", "failed_llm"]
EvidenceKind = Literal["event", "chunk", "global_chunk", "rule_match", "enrichment", "signal"]
EnrichmentOutcome = Literal["found", "not_found", "failed"]
RecommendationKind = Literal["investigate", "fix", "verify"]


@dataclass(frozen=True)
class IncidentInfo:
    id: str
    number: int | None
    title: str
    category: str
    severity: str
    integration_name: str
    source_system: str
    target_system: str


@dataclass(frozen=True)
class EventItem:
    view: EventView
    execution_id: str

    @property
    def strong(self) -> bool:
        """Evento de aviso ou erro prova sintoma; INFO e DEBUG só contextualizam."""
        return self.view.severity in ("WARNING", "ERROR", "CRITICAL")


@dataclass(frozen=True)
class RuleItem:
    id: str
    rule_code: str
    rule_version: str
    category: str
    description: str
    execution_id: str
    matched_event_ids: tuple[str, ...]


@dataclass(frozen=True)
class KnowledgeItem:
    id: str
    origin: Literal["tenant", "global"]
    title: str
    heading: str | None
    content: str


@dataclass(frozen=True)
class EnrichmentItem:
    """Consulta de leitura no sistema de destino feita na etapa 2 (ticket #40): o registro com
    `field` igual à Referência existe em `entity`?"""

    id: str
    system: str
    entity: str
    field: str
    reference: str
    outcome: EnrichmentOutcome
    record_id: str | None
    record_status: str | None
    checked_at: datetime


@dataclass(frozen=True)
class SignalItem:
    """O retrato do sinal do Incidente (a linha de `soren.incident_signals`): o que foi medido
    e a série de agregados que sustenta a análise (até 144 pontos, só números)."""

    id: str
    kind: str
    service: str
    app_type: str
    threshold: float
    unit: str
    window_minutes: int
    observed: float
    peak: float
    first_breach_at: datetime
    last_breach_at: datetime
    series: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class SignalPeer:
    """Outro Incidente de sinal aberto da mesma Integração: contexto de impacto relativo no
    prompt, sem `ref` citável (a IA pode mencionar, não citar)."""

    category: str
    service: str
    severity: str


class EnrichmentPending(Exception):  # noqa: N818 - não é erro: o Diagnóstico espera a consulta
    """As consultas foram pedidas e ainda não voltaram: o Diagnóstico volta à fila e retoma
    quando o worker de Conectores responder."""


@dataclass(frozen=True)
class EvidenceDraft:
    kind: EvidenceKind
    ref_id: str
    label: str
    finding: str
    # Só do Evento: a chave de partição entra na FK composta.
    event_timestamp: datetime | None = None


@dataclass(frozen=True)
class HypothesisDraft:
    statement: str
    confidence: float | None


@dataclass(frozen=True)
class RecommendationDraft:
    text: str
    kind: RecommendationKind


@dataclass
class DiagnosisDraft:
    status: Status
    mode: Mode
    classification: str | None
    probable_cause: str | None
    confidence: float | None
    responsible_system: str | None
    requires_human_review: bool
    evidence: list[EvidenceDraft] = field(default_factory=list)
    hypotheses: list[HypothesisDraft] = field(default_factory=list)
    recommendations: list[RecommendationDraft] = field(default_factory=list)
    verification_notes: list[str] = field(default_factory=list)
    provider: str | None = None
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


class Loader(Protocol):
    async def incident(self) -> IncidentInfo | None: ...

    async def correlation(self) -> Sequence[EventItem]: ...

    async def rules(self) -> Sequence[RuleItem]: ...

    async def signal(self) -> Sequence[SignalItem]:
        """O retrato do sinal do Incidente; vazio num Incidente de Execuções."""
        ...

    async def signal_others(self) -> Sequence[SignalPeer]:
        """Até 5 outros Incidentes de sinal abertos da mesma Integração (contexto do prompt,
        sem `ref` citável)."""
        ...

    async def enrichment(self) -> Sequence[EnrichmentItem]:
        """Consultas da etapa 2; `EnrichmentPending` quando ainda não voltaram."""
        ...

    async def knowledge(self, query: str) -> Sequence[KnowledgeItem]: ...
