# Alertas e notificações (worker `notifier`)

Decisões em [ADR-0017](../adr/0017-alertas-por-worker-proprio.md); rotas em [docs/api/alerts.md](../api/alerts.md). A Tela 20 fica em **Mais → Alertas**.

## Fluxo

1. Incidente aberto ou atualizado e Conector em `failing` gravam `alert.evaluate` na outbox, por trigger, na mesma transação, se a Organização tem Regra ligada do tipo.
2. O relay publica (rodada de 40 s por minuto, olhando a outbox a cada 2 s) e o `notifier` avalia as Regras ligadas da Organização.
3. A cada minuto, `POST /alerts/scan` (`soren-…-alerts-scan`) avalia taxa de erro e Diagnóstico aguardando revisão.
4. Para cada Regra que casa: lock por assunto, no máximo uma entrega por canal e assunto a cada 15 min (canal com falha espera 5 min), silêncio da Regra e de cada Usuário (crítico fura), e entrega em cada canal. Tudo fica em `notification_deliveries` (`pending`, `sent`, `failed`, `suppressed`, `quiet`), que só gestores leem, por 30 dias.

## Canais

| Canal | Como entrega | Configuração |
|---|---|---|
| Push no PWA | Web Push com VAPID (`pywebpush`) para os aparelhos do público; assinatura que o serviço diz não existir mais (404/410) é apagada | `SOREN_VAPID_PRIVATE_KEY` (segredo `vapid-private-key`) no `notifier`, `SOREN_VAPID_PUBLIC_KEY` (tfvars `vapid_public_key`) na API, `SOREN_VAPID_SUBJECT` |
| E-mail | SMTP (`SMTP_URL`, o mesmo dos avisos de Cota) para o público | `audience`: gestores ou todos |
| Slack | POST no Incoming Webhook, texto com o link | webhook no Vault |
| Microsoft Teams | POST de um Adaptive Card no Incoming Webhook ou no Workflows | webhook no Vault |

Gerar as chaves VAPID uma vez por ambiente:

```sh
uv run python -c "from py_vapid import Vapid02; v = Vapid02(); v.generate_keys(); \
  import base64; from cryptography.hazmat.primitives import serialization as s; \
  print('privada:', v.private_pem().decode()); \
  print('pública:', base64.urlsafe_b64encode(v.public_key.public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)).decode().rstrip('='))"
```

A privada vai para a variável compartilhada `VAPID_PRIVATE_KEY` do Railway, em PEM como sai daqui (o `notifier` também aceita DER em base64); a pública, para `VAPID_PUBLIC_KEY`. Trocar as chaves invalida as assinaturas existentes: cada Usuário ativa o push de novo.

## Conteúdo

Só título, severidade, Integração, Ambiente e link. Nunca log, Evidência, Referência de negócio ou mensagem de erro do sistema do cliente.

## Webhooks de saída (#42)

Mesmo worker, tópico `webhook.deliver` (primeira tentativa) e a varredura `POST /alerts/scan` (as seguintes). Rotas, payload e verificação da assinatura em [docs/api/webhooks.md](../api/webhooks.md).

- Os triggers em `incidents`, `diagnoses` e `diagnosis_feedback` criam uma entrega por webhook ligado e inscrito no evento. A contagem de Execuções do Incidente não gera `incident.updated`.
- Cada tentativa reserva a entrega por 2 min, monta o corpo `webhook.v1` (do retrato gravado na hora do evento) na primeira vez, assina (`X-SOREN-Signature`) e envia pela rede que só conecta em IP público (IPv4 primeiro, com os outros endereços conferidos de reserva), sem seguir redirecionamento, com prazo total de 15 s e lendo só 1 KB da resposta. Qualquer falha depois da reserva conta como tentativa: nada fica preso. A varredura envia até 10 ao mesmo tempo.
- Falhou: tenta de novo em 1, 2, 4… até 60 min, por até 24 h (`abandoned` depois). 50 falhas seguidas desligam o webhook e mandam e-mail aos Owners e Admins; religar pela tela zera a contagem.
- O segredo de cada webhook fica no Vault (`soren/webhook/<id>`) e sai junto quando o webhook ou a Organização é apagada.
