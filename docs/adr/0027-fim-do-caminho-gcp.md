# Fim do caminho GCP: Railway como única infraestrutura

O produto deixa de ter dois caminhos de infraestrutura. A partir daqui só existe o **Railway**
([ADR-0024](0024-railway-com-rabbitmq.md), `.railway/railway.ts`), com RabbitMQ como fila única.
O Terraform do GCP (`infrastructure/terraform`), os workflows de deploy no GCP (`deploy.yml` e
`deploy-environment.yml`) e o adaptador do Pub/Sub são removidos.

## O que muda

| Antes (GCP) | Agora (Railway) |
|---|---|
| Cloud Run para API e workers | um serviço por processo no Railway (`api`, `worker-*`, `scheduler`) |
| Pub/Sub com assinaturas push | RabbitMQ com volume, uma fila por tópico ([ADR-0024](0024-railway-com-rabbitmq.md)) |
| Cloud Scheduler | o serviço `scheduler` (`python -m soren_worker.scheduler`) |
| Secret Manager | variáveis compartilhadas do projeto no Railway (`ctx.shared.*`) |
| Artifact Registry + Workload Identity Federation | build do Dockerfile direto no Railway (`github` source) |
| Load Balancer, Cloud NAT, Cloud Armor | proxy de borda do Railway |

A publicação do Soren passa a ser: API, workers, `scheduler` e RabbitMQ sobem só pelo
`.railway/railway.ts`, aplicado com `railway config plan` e `railway config apply`
([railway.md](../operations/railway.md)).

## O que continua no GCP como serviço externo

O GCP deixa de ser a plataforma, mas não some do produto:

- **Conector Google Cloud Logging** (`soren_connectors/gcp`): lê os logs do GCP do cliente. É fonte
  de dados, não infraestrutura.
- **Vertex AI** (`soren_diagnosis_engine/llm/vertex.py`): provedor de LLM alternativo em
  `southamerica-east1`, para os perfis `br_region` e `dedicated`. Continua lendo `GCP_PROJECT_ID`
  das variáveis compartilhadas do Railway.

## Revisões pendentes (herdadas do GCP)

Itens que dependiam do GCP como plataforma e ainda não têm substituto fechado. Cada um fica
documentado em [pendencias.md](../operations/pendencias.md) até ser decidido:

- **Observabilidade (#34):** o tracing já é OTel (`OTEL_ENABLED`) e pode exportar para qualquer
  backend OTel; o exportador atual ainda é o Cloud Trace. As métricas de plataforma
  (`MonitoringWriter`, `custom.googleapis.com/soren/*`) e o alerta por medida ainda apontam para o
  Cloud Monitoring. Decisão entre a observabilidade do Railway e um OTel externo fica em aberto.
- **Backup do Storage no GCS (#33):** o job `/backup/storage` (`GcsTarget`) depende do servidor de
  metadados do GCP. Fora do agendador local até existir um destino de objeto fora do GCP.
- **Região dos dados de IA (#45):** o perfil `br_region` continua no Vertex em
  `southamerica-east1`; isso é configuração do Vertex, não infraestrutura.

## Consequências

- **Um caminho só de deploy e de mensageria:** menos segredos, menos documentação e menos testes
  para manter. Os testes de integração do CI sobem Supabase local e RabbitMQ, sem emulador de
  Pub/Sub.
- **Sem aprovação manual por GitHub Environment:** o deploy no Railway segue o modelo de
  ambientes do Railway, fora dos workflows do GitHub.
- **A DLQ passa a ser do RabbitMQ** (`aid.dead.<tópico>`, retenção de 7 dias), e não mais a
  assinatura `<tópico>.dlq` do Pub/Sub.
