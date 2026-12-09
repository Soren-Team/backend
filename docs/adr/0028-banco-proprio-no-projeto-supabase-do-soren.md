# Banco próprio: projeto Supabase do Soren

O Soren deixa de usar o schema `doctor` no projeto Supabase compartilhado com o jayv-coder
(`exvsozyemolrjbjetqww`) e passa a ter um projeto próprio: **`gllbvpxudusuluygmwvp`**, em
`sa-east-1`. Substitui a [ADR-0009](0009-doctor-no-projeto-supabase-do-jayv-coder.md).

## Decisão

- O repositório `Soren-Team/supabase` guarda o banco do Soren: uma **baseline única**
  (`migrations/20261209120000_baseline.sql`) com os schemas `soren` e `soren_read`, mais o mínimo
  de `public` de que o produto depende (perfis, Organizações, membros, papel de admin).
- Não há mais o prefixo `_doctor_` nem o desvio de deploy (`apply-doctor-migrations.py`): quem
  marca o aplicado é a CLI do Supabase (`supabase db push`).
- O backend aponta o submódulo `vendor/supabase` para `Soren-Team/supabase` e o
  `supabase/config.toml` para `gllbvpxudusuluygmwvp`.

## Consequências

- O projeto `gllbvpxudusuluygmwvp` é o ambiente de **dev/QA** do time. A produção será um
  projeto Supabase separado, ainda não criado. Dev, staging e produção do Soren não dividem mais
  o banco com o jayv-coder; nada do Soren toca dados do JayV.
- `soren_read` é o único schema do produto exposto na API de dados do Supabase (sem `soren`).
