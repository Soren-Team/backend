# Integrações

Exigem `Authorization: Bearer <JWT do Supabase Auth>` e Organização ativa. Todo Papel lista. Cadastrar, alterar e arquivar exigem Owner ou Admin com `aal2`, conforme a linha "Gerenciar integrações e conectores" da matriz do ticket #6. O banco confere de novo o Papel, lido da tabela (`soren.is_manager()`), então quem foi rebaixado perde a escrita na hora, mesmo com JWT antigo, e recebe `403`.

| Rota | Efeito |
|---|---|
| `GET /api/v1/integrations` | Integrações da Organização ativa, sem as arquivadas; `?include_archived=true` inclui |
| `POST /api/v1/integrations` | Cadastra → `201` com a Integração |
| `PATCH /api/v1/integrations/{id}` | Altera só os campos enviados; `description` e `owner_team` aceitam `null` |
| `POST /api/v1/integrations/{id}/archive` | Arquiva → `200`; repetir devolve a arquivada, com a data original |
| `DELETE /api/v1/integrations/{id}` | Exclui de verdade → `204`, só quando `deletable`; leva junto os Mapas de identificadores e os de colunas |

Corpo do `POST`:

```json
{
  "name": "Pedidos Salesforce → SAP",
  "source_system": "salesforce",
  "target_system": "sap",
  "environment": "prd",
  "owner_team": "Squad Pedidos",
  "description": "Pedidos aprovados no Salesforce viram ordens de venda no SAP."
}
```

- `source_system` e `target_system`: `sap`, `salesforce`, `gcp` ou `other`. `environment`: `dev`, `hml` ou `prd`.
- O nome é único por Organização e Ambiente entre as ativas: arquivar libera o nome. O mesmo nome vale em outra Organização.
- O payload não define tenant, autor nem arquivamento: campos extras viram `422`.
- Exclusão física só sem histórico nem configuração ligada (`deletable` na lista): com Execuções, Eventos, Incidentes, estatísticas por hora (o painel, que fica mesmo depois da retenção das Execuções), Conectores, Agentes, tokens ou lotes de ingestão, Importações ou Regras de alerta que a citam, o `DELETE` responde `409 integration_in_use`, e o caminho é arquivar. Arquivada, ela some das listas padrão e fica congelada: não volta e não muda. Os Conectores (ticket #14) devem ignorar Integrações arquivadas ao sincronizar.
- `error_rate_24h`: falhas ÷ Execuções das últimas 24 h, pelas estatísticas por hora (as mesmas do painel); `null` sem Execuções no período: sem Execução não há taxa, nem 0%.
- `deletable`: `true` quando a Integração pode ser excluída de verdade (sem histórico nem configuração ligada); a tela só oferece Excluir nesse caso.

## Erros (`application/problem+json`)

| Status | `code` | Quando |
|---|---|---|
| 401 | `unauthorized` | Token ausente, inválido ou expirado |
| 403 | `no_active_tenant` | Sem Organização ativa |
| 403 | `forbidden` | Papel não permite a ação |
| 403 | `mfa_required` | Escrita com sessão `aal1` |
| 404 | `not_found` | Integração inexistente nesta Organização |
| 409 | `integration_exists` | Nome e Ambiente já usados por uma Integração ativa desta Organização |
| 409 | `integration_archived` | `PATCH` em Integração arquivada |
| 409 | `integration_in_use` | `DELETE` em Integração com histórico (arquive) |
| 422 | `validation_error` | Corpo inválido |
