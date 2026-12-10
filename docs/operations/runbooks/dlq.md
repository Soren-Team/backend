# Alerta: DLQ com mensagens

**Disparo:** uma fila `soren.dead.<tópico>` com mensagem por mais de 5 min. Uma mensagem só chega à
DLQ depois de 5 entregas recusadas pelo worker.

1. Ache o tópico no alerta e o worker que o consome (`workers/relay/src/soren_relay/topics.py`,
   `TOPICS`).
2. Worker logs at that time (Dokploy, in Logs, filtering by `topic` and `severity>=ERROR`). The
   logs carry only ids (`message_id`, `tenant_id`), never the payload.
3. Abra o trace da mensagem: o log tem `logging.googleapis.com/trace`, e o span
   `consume <tópico>` mostra onde falhou.
4. **Erro de código ou de dado:** corrija, publique e reprocesse. Pegue a mensagem da fila
   `soren.dead.<tópico>` e republique no tópico original; os handlers são idempotentes, então
   reprocessar não duplica.
5. **Mensagem que nunca vai passar** (Integração apagada, por exemplo): retire da DLQ e registre
   no ticket do incidente.
6. `/admin/health` (relay) e o dashboard confirmam a volta ao normal.
