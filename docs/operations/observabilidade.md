# Observabilidade da plataforma

Ticket #34. A plataforma avisa quando ela própria falha, antes do cliente perceber. Com o fim do
caminho GCP ([ADR-0027](../adr/0027-fim-do-caminho-gcp.md)), o tracing é OTel e pode exportar
para qualquer backend; as métricas de plataforma ainda apontam para o Cloud Monitoring e ficam
como pendência até a decisão entre a observabilidade do Dokploy e um OTel externo.

## Traces de ponta a ponta

```text
cliente ─traceparent─▶ API (span HTTP) ─soren.traceparent─▶ outbox (coluna traceparent)
  ─▶ relay (atributo traceparent na mensagem) ─▶ worker (span "consume <tópico>")
  ─▶ ingestão (span "soren.events insert")
```

- A API (`tenant_tx`, `anonymous_tx`) e os workers (`platform_role`, `tenant_role`) põem o
  `traceparent` do span atual na sessão. O trigger `outbox_messages_traceparent` grava o valor em
  cada mensagem, inclusive nas que as funções do banco criam.
- O relay publica o valor como atributo da mensagem, e o runtime dos workers abre o span da
  mensagem como filho dele. O teste `workers/runtime/tests/test_trace_end_to_end.py` comprova o
  critério de aceite: um Evento injetado na API chega à gravação em `soren.events` num único
  trace.
- Exportação via OTel com `OTEL_ENABLED=true` (o exportador atual é o Cloud Trace; a troca para
  um backend externo é a ADR-0027). O worker envia os spans ao fim de cada mensagem, porque fora
  das requisições a CPU para e a instância pode sumir com spans na fila.

## Logs

JSON na saída padrão (`soren_observability.logs`), que o Dokploy coleta, com `severity`,
`request_id`, `tenant_id`, `topic`, `message_id`, `worker` e a ligação ao trace
(`logging.googleapis.com/trace`, com o `GCP_PROJECT_ID`). Só esses campos entram, nunca payload,
e-mail ou Referência. O traceback perde os `[parameters: …]` do SQLAlchemy e o `DETAIL` do
Postgres, que trazem valores. O erro 500 da API e a falha de um worker ficam registrados com o
`request_id`, ou o tópico e a mensagem.

## Métricas

| Métrica | De onde |
|---|---|
| lag e pendentes da outbox, travadas | `soren.platform_health()` → `custom.googleapis.com/soren/*`, a cada minuto (worker de diagnóstico) |
| lag e lotes da ingestão, Conectores em `failing`, Sincronizações p95 | idem |
| Diagnósticos na fila, p95 da última hora, falha e tokens do LLM | idem |
| conexões no Postgres | idem (`pg_stat_activity`) |
| CPU e disco do Supabase | Metrics API do Supabase (`/customer/v1/privileged/metrics`), pela chave de serviço |
| DLQ e mensagem mais antiga sem ack | RabbitMQ (filas `soren.dead.*`) |
| error rate and latency of the API | API logs and trace: Dokploy measures CPU, memory, disk and network, not latency |

O envio ao Cloud Monitoring (`MonitoringWriter`) é a pendência da ADR-0027: enquanto não houver
destino fora do GCP, o job `/platform/metrics` fica fora do agendador local. O tempo por etapa de
um Diagnóstico fica no trace (`consume diagnosis.requested`) e na coluna `stage`.

## Alertas

Todos vão para o e-mail do plantão (`alert_emails`) e, se configurado, para o canal de plantão
(`oncall_webhook_url`). Cada um aponta para o seu runbook:

| Alerta | Limite | Runbook |
|---|---|---|
| DLQ com mensagens | > 0 por 5 min | [dlq](runbooks/dlq.md) |
| Lag da outbox | > 5 min | [outbox-lag](runbooks/outbox-lag.md) |
| API com 5xx | > 1% por 5 min | [api-5xx](runbooks/api-5xx.md) |
| Workers sem processar | mensagem sem ack > 10 min | [workers-parados](runbooks/workers-parados.md) |
| CPU do Supabase | > 80% por 15 min | [supabase-cpu](runbooks/supabase-cpu.md) |
| Erro do LLM | > 10% na última hora | [llm-erros](runbooks/llm-erros.md) |
| Mensagens da outbox travadas | > 0 (recusadas 10 vezes) | [outbox-lag](runbooks/outbox-lag.md) |
| Filas de ingestão e Diagnóstico paradas | > 10 min | [workers-parados](runbooks/workers-parados.md) |
| Medidas sem chegar | 10 min sem ponto, ou Metrics API fora | [metricas-ausentes](runbooks/metricas-ausentes.md) |

Os limites das medidas da plataforma ficam num arquivo só,
`packages/observability/src/soren_observability/limits.json`: o `/admin/health` avalia com os
mesmos números.

## Status interno

`GET /admin/health` no `worker-relay`: as medidas de `platform_health()` e a última CPU e disco
do Supabase, com os mesmos limites dos alertas (`limits.json`). Mostra `status` `ok` ou
`degraded` e o runbook de cada medida fora do limite; medida sem dado conta como fora. O relay só
atende na rede privada do compose (nenhum domínio público). Os números são de todas as
Organizações juntas, sem `tenant_id`.
