# Alerta: workers sem processar por 10 min

**Disparo:** numa fila `soren.<tópico>`, a mensagem mais antiga sem ack tem mais de 10 min. O
`/admin/health` mostra também `ingestion_lag_seconds` e `diagnosis_queue_seconds`.

1. **O worker responde?** Serviço `worker-<nome>` no Railway: deploy saudável e logs. O
   `/healthz` responde 503 enquanto o worker não consome.
2. **Lento ou travado:** traces `consume <tópico>` com duração alta mostram a etapa (LLM,
   Storage, banco). No diagnóstico, um LLM lento segura a fila até o timeout de 600 s.
3. **Concorrência:** com as 8 mensagens simultâneas do worker esgotadas e a fila crescendo, suba
   a concorrência respeitando a fatia do Supavisor (`docs/operations/capacity.md`).
4. **Banco:** `db_connections` perto do máximo, ou a CPU do Supabase alta: siga
   [supabase-cpu](supabase-cpu.md).
5. Depois de normalizar, a fila drena sozinha. Se mensagens forem para a DLQ, siga [dlq](dlq.md).
