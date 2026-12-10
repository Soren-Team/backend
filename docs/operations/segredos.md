# Rotação de segredos

The secrets live in the **environment variables of the service in Dokploy**, and each service
reads only the ones `infrastructure/dokploy/docker-compose.yml` binds to it. No value goes to
chat, a ticket or a log.

**General rule:** add the new value to the variable, publish a new revision of the services that
read it (the change applies from the next deploy on) and confirm in `/admin/health` and in the
alerts before considering the rotation done. There is no "disable the old version": the variable
holds the new value for every service.

| Segredo | Quem lê | Rotação | Cuidado |
|---|---|---|---|
| `SUPABASE_DB_URL` | API e workers | a cada 90 dias, ou já se vazar | a senha do Postgres é do projeto do Soren: troque e avise o time |
| `SUPABASE_SERVICE_ROLE_KEY` | workers de ingestão e diagnóstico | se vazar | é do projeto inteiro: a rotação no Supabase afeta os serviços que usam a chave |
| `ANTHROPIC_API_KEY`, `VOYAGE_API_KEY` | worker de diagnóstico | a cada 90 dias | crie a chave nova no console do provedor antes de revogar a antiga |
| `SMTP_URL` | API e worker de diagnóstico | com a senha do provedor de e-mail | teste com um convite |
| `SUPABASE_ACCESS_TOKEN` | worker `notifier` (SSO, #48) | a cada 90 dias, ou já se vazar | token pessoal da Management API: dá poder sobre o projeto inteiro. Crie o novo antes de revogar o antigo e confira com um `PUT /api/v1/sso` de teste |
| `HMAC_MASTER_KEY` | API e worker de ingestão | **não rotacione sem plano** | a Referência de negócio é HMAC dela: trocar a chave faz as buscas por pedido antigo pararem de achar. Rotação exige reprocessar as Referências (ticket próprio) |
| Tokens de ingestão (`soren_ing_…`) | sistemas do cliente | pelo cliente, na tela | revogar é imediato; crie o novo antes |
| Chaves dos Conectores | Vault do Supabase | pelo cliente, editando o Conector | a antiga sai do Vault na edição |

Depois de uma rotação, confira o `/admin/health` e os alertas: credencial errada aparece como 5xx
na API, como lote de ingestão em falha ou como `supabase_metrics_up = 0`.
