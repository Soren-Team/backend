"""Diagnóstico só com as Regras (etapa 3): o modo `rules_only` e o caminho quando a Cota de IA
acaba ou o LLM falha. Regra classifica sintoma; não aponta o Sistema responsável (ADR-0003)."""

from collections.abc import Sequence

from soren_diagnosis_engine.diagnosis.model import (
    DiagnosisDraft,
    EventItem,
    EvidenceDraft,
    IncidentInfo,
    Mode,
    RecommendationDraft,
    RuleItem,
    SignalItem,
    Status,
)
from soren_diagnosis_engine.incidents import SIGNAL_LABELS

MAX_EVENTS_PER_RULE = 3
# Heurística (não calibrada): Regra sozinha prova o sintoma, não a causa.
RULES_CONFIDENCE = 0.5
RECURRING_CONFIDENCE = 0.6

RECOMMENDATIONS: dict[str, tuple[RecommendationDraft, ...]] = {
    "TIMEOUT": (
        RecommendationDraft(
            "Verifique a latência e o timeout configurado no sistema de destino no horário da"
            " falha.",
            "investigate",
        ),
        RecommendationDraft(
            "Confirme no destino se a operação foi concluída antes de reprocessar, para não"
            " duplicar.",
            "verify",
        ),
    ),
    "AUTH": (
        RecommendationDraft(
            "Confira a validade e as permissões da credencial usada pela integração.", "investigate"
        ),
    ),
    "RATE_LIMIT": (
        RecommendationDraft(
            "Compare o volume de chamadas com o limite do sistema de destino no período.",
            "investigate",
        ),
    ),
}
GENERIC = (
    RecommendationDraft(
        "Analise na Timeline os Eventos de erro e o que veio logo antes deles.", "investigate"
    ),
    RecommendationDraft("Confirme no sistema de destino o estado final da operação.", "verify"),
)

# As recomendações dos incidentes de sinal (entrega 7): tabela fixa do domínio, sempre ações
# humanas, nenhuma ação automática.
SIGNAL_RECOMMENDATIONS: dict[str, tuple[RecommendationDraft, ...]] = {
    "SIGNAL_LATENCY": (
        RecommendationDraft(
            "Compare a latência p95 do serviço no Monitoring com o histórico das últimas 24 h.",
            "investigate",
        ),
        RecommendationDraft(
            "Confira se houve deploy ou mudança de escala no serviço no início da violação.",
            "investigate",
        ),
    ),
    "SIGNAL_ERRORS": (
        RecommendationDraft(
            "Abra a Timeline das Execuções com erro do serviço e agrupe pelo código HTTP.",
            "investigate",
        ),
        RecommendationDraft(
            "Confirme no sistema de destino se há incidente declarado no período.",
            "investigate",
        ),
    ),
    "SIGNAL_TIMEOUT": (
        RecommendationDraft(
            "Verifique os timeouts e os limites do serviço e do gateway no início da violação.",
            "investigate",
        ),
    ),
    "SIGNAL_STOPPED": (
        RecommendationDraft(
            "Confira no projeto do conector se o serviço existe e está servindo tráfego.",
            "investigate",
        ),
    ),
    "SIGNAL_VOLUME": (
        RecommendationDraft(
            "Compare o volume do período com o histórico e veja se há chamador novo ou removido.",
            "investigate",
        ),
    ),
    "SIGNAL_BACKLOG": (
        RecommendationDraft(
            "Confira o backlog da assinatura do Pub/Sub e o ritmo dos consumidores.",
            "investigate",
        ),
    ),
}


def event_label(item: EventItem) -> str:
    return f"{item.view.operation} · {item.view.severity}"[:300]


def event_finding(item: EventItem) -> str:
    view = item.view
    parts = [
        f"HTTP {view.http_status}" if view.http_status else "",
        view.code,
        view.message,
    ]
    text = " · ".join(part for part in parts if part)
    return (text or f"Evento {view.severity} em {view.operation}")[:1000]


def event_evidence(item: EventItem, finding: str | None = None) -> EvidenceDraft:
    return EvidenceDraft(
        kind="event",
        ref_id=item.view.id,
        label=event_label(item),
        finding=(finding or event_finding(item))[:1000],
        event_timestamp=item.view.timestamp,
    )


def rule_evidence(rule: RuleItem, finding: str | None = None) -> EvidenceDraft:
    return EvidenceDraft(
        kind="rule_match",
        ref_id=rule.id,
        label=f"{rule.rule_code} · {rule.description}"[:300],
        finding=(finding or f"A Regra {rule.rule_code} ({rule.category}) disparou na Execução.")[
            :1000
        ],
    )


def signal_finding(category: str, signal: SignalItem) -> str:
    """O fato medido, como o `probable_cause` do modo só regras para o sinal. Aceita a
    categoria do Incidente (`SIGNAL_*`) ou o tipo do sinal (`latency`...)."""
    kind = category.removeprefix("SIGNAL_").lower()
    service, window = signal.service, signal.window_minutes
    if kind == "latency":
        return (
            f"p95 de {signal.observed / 1000:g} s contra o limite de"
            f" {signal.threshold / 1000:g} s por {window} min no serviço {service}."
        )
    if kind == "errors":
        return (
            f"taxa de erros de {signal.observed:g}% contra o limite de"
            f" {signal.threshold:g}% por {window} min no serviço {service}."
        )
    if kind == "timeout":
        return (
            f"{signal.observed:g} estouros (HTTP 504) contra o limite de"
            f" {signal.threshold:g} por {window} min no serviço {service}."
        )
    if kind == "stopped":
        return f"o serviço {service} está sem chamadas (o limite é {signal.threshold:g} min)."
    if kind == "volume":
        return (
            f"volume de {signal.observed:g} chamadas fora da faixa configurada por"
            f" {window} min no serviço {service}."
        )
    return (
        f"mensagem do Pub/Sub esperando há {signal.observed / 60:g} min contra o limite de"
        f" {signal.threshold / 60:g} min no serviço {service}."
    )


def signal_label(signal: SignalItem) -> str:
    kind = SIGNAL_LABELS.get(f"SIGNAL_{signal.kind.upper()}", signal.kind)
    return f"{kind} · {signal.service}"[:300]


def signal_evidence(signal: SignalItem, finding: str | None = None) -> EvidenceDraft:
    return EvidenceDraft(
        kind="signal",
        ref_id=signal.id,
        label=signal_label(signal),
        finding=(finding or signal_finding(signal.kind, signal))[:1000],
    )


def signal_draft(
    incident: IncidentInfo,
    signal: SignalItem,
    *,
    mode: Mode,
    status: Status = "published",
) -> DiagnosisDraft:
    """O diagnóstico só regras de um Incidente de sinal: classifica com a categoria, aponta o
    fato medido como causa provável e não aponta Sistema responsável. A IA não muda a
    severidade nem o status do Incidente — nada aqui toca neles."""
    finding = signal_finding(incident.category, signal)
    if not signal.series:
        # Retrato vazio (a série não chegou): o fato medido fica, mas não sustenta análise.
        return DiagnosisDraft(
            status="inconclusive" if status == "published" else status,
            mode=mode,
            classification=incident.category,
            probable_cause=finding,
            confidence=None,
            responsible_system=None,
            requires_human_review=True,
            evidence=[signal_evidence(signal, finding)],
            recommendations=list(SIGNAL_RECOMMENDATIONS.get(incident.category, GENERIC)),
            verification_notes=[
                "O retrato do sinal está vazio: sem a série, nada sustenta a análise."
            ],
        )
    return DiagnosisDraft(
        status=status,
        mode=mode,
        classification=incident.category,
        probable_cause=finding,
        confidence=RULES_CONFIDENCE,
        responsible_system=None,
        requires_human_review=True,
        evidence=[signal_evidence(signal, finding)],
        recommendations=list(SIGNAL_RECOMMENDATIONS.get(incident.category, GENERIC)),
    )


def rules_draft(
    incident: IncidentInfo,
    events: Sequence[EventItem],
    rules: Sequence[RuleItem],
    *,
    mode: Mode,
    status: Status = "published",
) -> DiagnosisDraft:
    by_id = {item.view.id: item for item in events}
    evidence: list[EvidenceDraft] = []
    seen: set[str] = set()
    for rule in rules:
        evidence.append(rule_evidence(rule))
        for event_id in rule.matched_event_ids[:MAX_EVENTS_PER_RULE]:
            if event_id in by_id and event_id not in seen:
                seen.add(event_id)
                evidence.append(event_evidence(by_id[event_id]))
    if not rules:
        return DiagnosisDraft(
            status="inconclusive" if status == "published" else status,
            mode=mode,
            classification=incident.category,
            probable_cause=None,
            confidence=None,
            responsible_system=None,
            requires_human_review=True,
            recommendations=list(GENERIC),
            verification_notes=["Nenhuma Regra disparou nas Execuções do Incidente."],
        )
    executions = {rule.execution_id for rule in rules}
    main = rules[0]
    return DiagnosisDraft(
        status=status,
        mode=mode,
        classification=incident.category,
        probable_cause=(
            f"Sintoma identificado pela Regra {main.rule_code}: {main.description}"
            f" ({len(executions)} {'Execução' if len(executions) == 1 else 'Execuções'})."
        ),
        confidence=RECURRING_CONFIDENCE if len(executions) > 1 else RULES_CONFIDENCE,
        responsible_system=None,
        requires_human_review=True,
        evidence=evidence,
        recommendations=list(RECOMMENDATIONS.get(incident.category, GENERIC)),
    )
