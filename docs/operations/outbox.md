# Outbox e relay

Toda mensagem nasce em `doctor.outbox_messages`, na mesma transação do dado que a origina
(ADR-0001). Nenhum serviço publica direto.

| Quem grava na outbox | Tópico |
|---|---|
| `doctor.finish_import` (Importação concluída) | `ingestion.raw` |
| `doctor.accept_ingestion_batch` (`POST /ingestion/events`) | `ingestion.raw` |
| Worker de ingestão (Importação ou lote processado) | `correlation.requested` |
| Agendador dos Conectores (`POST /schedule`, a cada minuto) | `connector.sync` |
| Worker de Conectores (cada lote coletado) | `ingestion.raw` |
| Worker de correlação (continuação, com mais de 2.000 pendentes) | `correlation.requested` |
| Fechamento das Execuções (`POST /close`, a cada minuto) | `rules.evaluate` |
| Worker de diagnóstico (Incidente aberto ou com Execução nova) | `incident.opened`, `incident.updated` |

O relay é o serviço `worker-relay`, com a mesma imagem dos workers e `WORKER_NAME=relay`. O
agendador o chama a cada minuto (`POST /relay`). Cada rodada faz o seguinte:

1. pega até 100 mensagens pendentes por vez, com `FOR UPDATE SKIP LOCKED`, então dois relays
   juntos não publicam a mesma linha;
2. publica cada uma na exchange `aid` do RabbitMQ, com `tenant_id` e `outbox_id` nos atributos, e
   só identificadores nos logs;
3. marca `published_at`, ou soma uma tentativa se o broker recusou (tópico sem fila).

A entrega é pelo menos uma vez: se o commit falhar depois do publish, a mensagem sai de novo, e
os consumidores são idempotentes. Mensagem com 10 tentativas para de ser tentada e fica na tabela
para investigação.

```sql
-- Lag e pendências (o painel do ticket #34 vai ler o mesmo).
select topic, count(*) as pendentes, max(attempts) as tentativas, min(created_at) as mais_antiga
from doctor.outbox_messages where published_at is null group by topic;
```

Só o relay publica nos tópicos. Os workers consomem as filas dos seus tópicos e, depois de 5
falhas, a mensagem vai para a DLQ do tópico (`aid.dead.<tópico>`). Quem conecta (relay e workers)
declara as filas; a declaração é idempotente ([railway.md](railway.md), ADR-0024).
