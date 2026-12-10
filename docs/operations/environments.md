# Ambientes

O projeto Supabase do Soren **`gllbvpxudusuluygmwvp`** (`sa-east-1`, schema `soren`) é o ambiente
de **dev/QA** do time. A produção será um projeto Supabase separado, ainda não criado: nenhum
ambiente aponta para ela hoje. O banco não é mais compartilhado com o jayv-coder
([ADR-0028](../adr/0028-banco-proprio-no-projeto-supabase-do-soren.md)).

## Aplicar migrações

A base do Soren é uma **baseline única** (`migrations/20261209120000_baseline.sql`) no repositório
`Soren-Team/supabase`, já com os schemas `soren` e `soren_read`. Não há mais o prefixo `_soren_`
nem o desvio de deploy: quem marca o aplicado é a CLI, não um script.

```bash
supabase db push          # aplica o que falta (a CLI usa supabase_migrations.schema_migrations)
supabase db lint --schema soren --fail-on warning
supabase test db
```

No CI do backend, o job `database` sobe o Supabase local com o submódulo `vendor/supabase`
(`Soren-Team/supabase`, [ADR-0022](../adr/0022-banco-no-repositorio-supabase.md)).

## Ligar o Custom Access Token Hook

`config.toml` só vale localmente. Sem o hook, o JWT não traz `tenant_id` e o Soren não funciona.
Em Authentication → Hooks, escolha o schema `soren` e a função `custom_access_token_hook`.

## Configuração de Auth

Templates de e-mail, política de senha e TOTP são do projeto. As URLs do Soren ficam na lista de
redirecionamento, com curinga: `https://soren.dev/auth/callback**`.

## Where each part runs

| Part | Where |
|---|---|
| Database, Auth, Storage, Realtime, Vault | the Supabase project `gllbvpxudusuluygmwvp`, region `sa-east-1` |
| Backend: API, six workers, scheduler and RabbitMQ | a VPS with Dokploy, at Hostinger, in Brazil ([dokploy.md](dokploy.md)) |
| Site | Railway, project `Soren` ([railway.md](railway.md)) |

The backend and the database are in the same region, so a query does not cross the continent
([ADR-0031](../adr/0031-backend-on-dokploy-and-site-on-railway.md)). Production will be a separate
Supabase project, not created yet.
