"""Tópicos da plataforma: a fonte única dos nomes e dos workers que os consomem.

As filas do RabbitMQ (`soren_relay.rabbit`) e os handlers dos workers (`soren_worker.main`) derivam
daqui. No Railway, cada tópico vira a fila `soren.<tópico>` na exchange `soren`, consumida pelo
worker do tópico.
"""

# Tópico → (worker que consome, prazo do ack em segundos).
TOPICS: dict[str, tuple[str, int]] = {
    "ingestion.raw": ("ingestion", 300),
    "ingestion.normalized": ("correlation", 300),
    "correlation.requested": ("correlation", 300),
    "rules.evaluate": ("diagnosis", 600),
    "incident.opened": ("diagnosis", 600),
    "incident.updated": ("diagnosis", 600),
    "knowledge.index": ("diagnosis", 600),
    "diagnosis.requested": ("diagnosis", 600),
    "diagnosis.published": ("diagnosis", 600),
    "usage.threshold": ("diagnosis", 600),
    "report.requested": ("diagnosis", 600),
    "connector.sync": ("connectors", 600),
    "enrichment.requested": ("connectors", 600),
    "alert.evaluate": ("notifier", 300),
    "webhook.deliver": ("notifier", 300),
    "itsm.ticket": ("notifier", 300),
    "itsm.sync": ("notifier", 300),
    "itsm.comment": ("notifier", 300),
    "sso.domain": ("notifier", 300),
    "sso.sync": ("notifier", 300),
}
