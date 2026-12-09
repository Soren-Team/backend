# Convenções do banco (Supabase Postgres)

Base: [ADR-0004](../docs/adr/0004-isolamento-multi-tenant-rls-e-fks-compostas.md). O tenant vem **só** do JWT (claim `tenant_id`, emitida pelo Custom Access Token Hook) e toda política passa pelos helpers do schema `soren`. O projeto é próprio do Soren ([ADR-0028](../docs/adr/0028-banco-proprio-no-projeto-supabase-do-soren.md)): o que é do produto fica no schema `soren`, e `public` guarda só o mínimo compartilhado (perfis, Organizações, membros).

## Helpers (`soren`, não exposto pelo PostgREST)

| Função | Retorna |
|---|---|
| `soren.current_tenant_id()` | `uuid` da Organização ativa, ou `null` sem claim |
| `soren.current_tenant_role()` | `owner` · `admin` · `analyst` · `viewer`, ou `null` |
| `soren.has_role(variadic text[])` | `true` se o Papel ativo está na lista |
| `soren.current_aal()` | `aal1` ou `aal2` (MFA verificado), ou `null`; ações administrativas exigem `aal2` |
| `soren.create_organization(name, slug, segment, llm_provider)` | cria Organização, Vínculo Owner e Organização ativa; `authenticated` só escreve nessas tabelas por aqui |
| `soren.list_organizations()` | Organizações ativas do Usuário, com o Papel: só para o seletor |
| `soren.switch_organization(target)` | troca a Organização ativa; `42501` sem Vínculo |
| `soren.require_manager()` | só para funções: exige Owner ou Admin com `aal2`, com o Papel **lido da tabela**, não do JWT |
| `soren.is_manager()` | `true` para Owner ou Admin com `aal2`, com o Papel **lido da tabela**: para políticas de escrita |
| `soren.set_updated_at()` | trigger `before update` que define `updated_at = now()` |

Nas políticas, envolva os helpers em `(select …)` para o Postgres avaliar uma vez por consulta, não por linha:

```sql
using (tenant_id = (select soren.current_tenant_id()))
```

## Checklist de tabela nova

- [ ] `tenant_id uuid not null references soren.tenants (id)` e `unique (tenant_id, id)`
- [ ] FKs para outras tabelas de tenant são **compostas**: `foreign key (tenant_id, x_id) references x (tenant_id, id)`
- [ ] `alter table … enable row level security` e políticas por operação e Papel
- [ ] `revoke all … from anon, authenticated` seguido só dos `grant` necessários (de coluna, quando couber)
- [ ] índices começam por `tenant_id` (exceção: índice GIN, que não aceita `tenant_id` na frente sem a extensão `btree_gin`. A chave indexada precisa carregar algo da Organização, e a consulta filtra `tenant_id` também. Caso atual: `events_cross_keys_idx`, cuja chave começa pelo id do Mapa)
- [ ] `updated_at` com o trigger `soren.set_updated_at()`
- [ ] teste pgTAP de isolamento em `tests/database/`: outro tenant não lê, não altera e não referencia
- [ ] funções com `set search_path = ''` e nomes qualificados; `security definer` só com justificativa e `revoke execute … from public`

## API

- `core` é a plataforma (auth, `tenant_tx`, erros, idempotência, rate limit, telemetria); cada módulo tem `router.py`, `service.py` e `repo.py` e só importa `core`. `uv run lint-imports` barra o resto.
- Novo módulo: crie o pacote em `soren_api/`, inclua no contrato de `pyproject.toml` e use `route_class=IdempotentRoute` com as dependências `rate_limit` e `idempotency`.
- Resposta com segredo exibido uma vez: use um dos nomes de `SECRET_FIELDS` (`secret`, `token`, `registration_token`, `install_command`) em `soren_api.core.idempotency`. A resposta guardada para a repetição sai com eles mascarados.

## Migrações

- Fonte única: o repositório `Soren-Team/supabase`, em `migrations/` (a baseline `20261209120000_baseline.sql` e as seguintes; submódulo em `vendor/supabase`, [ADR-0022](../docs/adr/0022-banco-no-repositorio-supabase.md)). Nunca edite uma migração já aplicada; crie outra.
- Quem marca o aplicado é a CLI (`supabase_migrations.schema_migrations`), no projeto próprio do Soren: ver [environments.md](../docs/operations/environments.md).
- Testes pgTAP do Soren ficam em `tests/soren/` daquele repositório.

## Testes

- `make db:test` roda `supabase test db` (pgTAP) na stack local. Os testes incluem `tests/helpers/tenancy.psql`, que oferece:
  - `tests.authenticate_as(user, tenant, role, aal)`, com `aal` padrão `aal1`;
  - `tests.authenticate_without_tenant(user)`;
  - `tests.authenticate_as_anon()`;
  - `tests.clear_authentication()`;
  - `tests.create_tenant(id, slug)`, `tests.add_member(tenant, user, role)` e `tests.create_user(id, email, metadata)`.
- Testes rodam só na stack local e no CI: o projeto hospedado é o do Soren.
- O inventário `30_conventions.test.sql` reprova tabela nova sem RLS, sem `tenant_id`, sem `unique (tenant_id, id)` ou com FK não composta, e função `security definer` sem `search_path` fixo ou executável por `public`. Exceção nova entra na lista do teste, com o motivo. A matriz `31_isolation_matrix.test.sql` cobre toda tabela com `tenant_id` sozinha: inclua uma linha de B para a tabela nova na fixture.
