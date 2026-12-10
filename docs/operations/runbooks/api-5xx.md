# Alerta: API com 5xx acima de 1%

**Trigger:** more than 1% of the responses of the `api` service in 5xx for 5 min (the source of
that metric still depends on the observability decision, #34).

1. **Recent deploy?** Compare the start of the alert with the last deploy of the `api` service
   on Dokploy. If they match, [go back to the previous commit](../dokploy.md#roll-back) and
   publish again.
2. **Banco:** `503 auth_unavailable` ou erros de conexão nos logs indicam Supabase ou Supavisor.
   Veja `db_connections` e a CPU do Supabase no dashboard (runbook [supabase-cpu](supabase-cpu.md)).
3. **Rota específica:** filtre os logs por `severity>=ERROR`; cada entrada tem `request_id` e o
   trace. O span mostra a etapa (banco, Storage, JWKS).
4. **Storage:** `503 storage_unavailable` vem do Supabase Storage (status.supabase.com).
5. Registre o incidente e a causa; o alerta fecha sozinho 30 min depois de normalizar.
