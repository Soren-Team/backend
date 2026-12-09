# Front próprio em soren.dev/app

O produto deixa de viver em `/[locale]/doctor` no site do JayV e passa a ter front próprio em
**`soren.dev/app`**, no mesmo domínio e deploy da landing. Substitui a
[ADR-0023](0023-app-no-site.md).

## Decisão

- O site do Soren (`Soren-Team/site`) serve a landing em `soren.dev` e o produto em
  `soren.dev/app`, com redirecionamento das rotas antigas `/[locale]/doctor/*`.
- A API e o `notifier` passam a montar links com `APP_URL = https://soren.dev` e caminho `/app/…`
  (alertas, webhooks, chamados, relatório compartilhado, callback do Jira).
- O domínio `soren.dev` é provisório.

## Consequências

- Os links que apontavam para `/doctor/…` passam a apontar para `/app/…`.
- O app OAuth do Jira troca a callback para `<APP_URL>/app/tickets/jira`.
