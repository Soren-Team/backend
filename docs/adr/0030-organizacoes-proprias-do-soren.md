# Organizações próprias do Soren

As Organizações deixam de vir do jayv-coder e passam a ser do Soren. Substitui a
[ADR-0025](0025-organizacoes-do-jayv-coder-no-doctor.md).

## Decisão

- Com o banco próprio (ADR-0028), as Organizações, os membros e o papel de admin vivem em
  `public` do projeto `gllbvpxudusuluygmwvp`, mantidos pelo Soren.
- Não há mais ativação de Organização vinda do jayv-coder: o fluxo `POST /orgs/{id}/enable` e o
  `available_organizations` (que listava as Organizações de lá) saem.

## Pendência

- As funções `coder_role`, `role_from_coder()` e o parâmetro `coder_role` de `join_if_room` ainda
  carregam o nome do jayv-coder na baseline do banco; renomeá-las muda a assinatura que o backend
  chama, então fica para um PR de acompanhamento desta ADR, junto com a remoção do fluxo de
  ativação.
