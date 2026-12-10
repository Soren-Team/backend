# Railway com RabbitMQ no lugar do Dokploy

> **Superseded by [ADR-0031](0031-backend-on-dokploy-and-site-on-railway.md).** The backend is
> back on a Dokploy VPS, now with this RabbitMQ: what this ADR says about the broker, the outbox,
> the queues, the retries and the DLQ still holds, and only the site stays on Railway. The
> `.railway/railway.ts` file it describes is removed in a later change.

O ambiente passa do Dokploy para o Railway, descrito em `.railway/railway.ts` (Infrastructure as
Code do Railway). O Pub/Sub dá lugar a um RabbitMQ com volume na rede privada do projeto. Com a
[ADR-0027](0027-fim-do-caminho-gcp.md), o Railway passa a ser a **única** infraestrutura: o
caminho GCP (Terraform, Cloud Run, Pub/Sub e Cloud Scheduler) foi removido.

O broker é escolhido por `AMQP_URL`, sempre presente no Railway:

- **Relay** (`soren_relay.rabbit.RabbitPublisher`): publica na exchange `soren` com a routing key do
  tópico, com `mandatory` e confirmação do broker. Mensagem sem fila conta tentativa na outbox.
- **Workers** (`soren_worker.rabbit.Consumer`): cada um consome as filas dos seus tópicos e chama o
  handler do runtime (`process`). A falha volta depois de uma espera crescente; depois da 5ª, vai
  para a DLQ do tópico, que guarda por 7 dias.

Os handlers, a outbox, os tópicos (`soren_relay.topics`) e os jobs do agendador
(`soren_worker.scheduler`) são os mesmos no único ambiente.

## Consequências

- **Uma mensageria só.** O CI de integração sobe Supabase local e um RabbitMQ real, sem emulador
  de Pub/Sub.
- **O broker é nosso.** O RabbitMQ roda num nó só, com volume e sem réplica. Reiniciar o broker
  não perde mensagem confirmada, porque as filas ficam no volume, e a que estava em processamento
  é reentregue. Perder o volume perde as mensagens em fila, mas não a outbox, que fica no banco.
- **O agendador chama os workers pela rede privada** (`worker-<nome>.railway.internal:8080`). As
  rotas dos jobs não têm autenticação: só a `api` tem domínio público.
- **Variáveis compartilhadas** guardam segredos e URLs. O `railway.ts` só as liga aos serviços,
  então nenhum segredo vai para o repositório.
- **Ficam de fora** do agendador local, até haver substituto fora do GCP (ADR-0027):
  - métricas no Cloud Monitoring;
  - backup do Storage no GCS;
  - tracing (OTEL desligado por padrão);
  - perfis de IA do Brasil e dedicado (Vertex AI, que continua como serviço externo).

## Considered Options

- **Emulador do Pub/Sub, como no Dokploy:** paridade com o GCP e quase nenhum código, mas o
  emulador guarda tudo em memória. Reiniciar perde as mensagens em trânsito e as assinaturas, que
  o agendador precisava recriar.
- **Kafka:** não tem confirmação nem reentrega por mensagem, então as novas tentativas e a DLQ
  viriam de tópicos extras mantidos pelo código. Um Diagnóstico de até 10 minutos seguraria a
  partição. Um broker de um nó pede pelo menos 1 GB de memória. O volume do produto, que sai da
  outbox, não usa o que o Kafka tem de melhor: replay e vazão alta.
- **Pub/Sub de verdade a partir do Railway:** cada worker precisaria de domínio público e de
  validar o OIDC do push, além de uma credencial de conta de serviço do GCP fora do GCP.
- **RabbitMQ também no GCP:** um caminho só no código, mas troca um serviço gerenciado por um
  broker a operar em produção.
