# Rotação de segredos

Os segredos ficam nas **variáveis compartilhadas do projeto no Railway** (`ctx.shared.*`), e cada
serviço lê só as que o `.railway/railway.ts` liga a ele. Nenhum valor vai para chat, ticket ou
log.

**Regra geral:** adicione o valor novo na variável compartilhada, publique uma nova revisão dos
serviços que a leem (uma mudança na variável dispara o redeploy) e confirme no `/admin/health`
e nos alertas antes de considerar a rotação concluída. Não há "desabilitar versão antiga": a
variável passa a ter o valor novo para todo o projeto.

| Segredo | Quem lê | Rotação | Cuidado |
|---|---|---|---|
| `SUPABASE_DB_URL` | API e workers | a cada 90 dias, ou já se vazar | a senha do Postgres é do projeto compartilhado com o jayv-coder (ADR-0009): troque em janela combinada |
| `SUPABASE_SERVICE_ROLE_KEY` | workers de ingestão e diagnóstico | se vazar | é do projeto inteiro: a rotação no Supabase afeta o jayv-coder |
| `ANTHROPIC_API_KEY`, `VOYAGE_API_KEY` | worker de diagnóstico | a cada 90 dias | crie a chave nova no console do provedor antes de revogar a antiga |
| `SMTP_URL` | API e worker de diagnóstico | com a senha do provedor de e-mail | teste com um convite |
| `SUPABASE_ACCESS_TOKEN` | worker `notifier` (SSO, #48) | a cada 90 dias, ou já se vazar | token pessoal da Management API: dá poder sobre o projeto inteiro, inclusive o jayv-coder. Crie o novo antes de revogar o antigo e confira com um `PUT /api/v1/sso` de teste |
| `HMAC_MASTER_KEY` | API e worker de ingestão | **não rotacione sem plano** | a Referência de negócio é HMAC dela: trocar a chave faz as buscas por pedido antigo pararem de achar. Rotação exige reprocessar as Referências (ticket próprio) |
| Tokens de ingestão (`soren_ing_…`) | sistemas do cliente | pelo cliente, na tela | revogar é imediato; crie o novo antes |
| Chaves dos Conectores | Vault do Supabase | pelo cliente, editando o Conector | a antiga sai do Vault na edição |

Depois de uma rotação, confira o `/admin/health` e os alertas: credencial errada aparece como 5xx
na API, como lote de ingestão em falha ou como `supabase_metrics_up = 0`.
