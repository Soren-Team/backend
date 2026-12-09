# O que falta configurar no ambiente real

Tudo foi validado na stack local e no CI. A configuração do Railway e do Supabase hospedado
(`exvsozyemolrjbjetqww`, compartilhado com o jayv-coder) fica para uma sessão no fim, com o
responsável. Esta lista cresce a cada ticket. O fim do caminho GCP está registrado na
[ADR-0027](../adr/0027-fim-do-caminho-gcp.md).

## Railway

- [ ] Criar o projeto no Railway, as variáveis compartilhadas e aplicar o `.railway/railway.ts`
      ([railway.md](railway.md)).
- [ ] Variáveis compartilhadas no Railway (no lugar do antigo Secret Manager):
  - `SUPABASE_DB_URL`;
  - `HMAC_MASTER_KEY`: 32+ bytes aleatórios, que nunca mudam depois do primeiro Evento, porque
    mudar quebra a busca por Referência;
  - `SMTP_URL`;
  - `SUPABASE_SERVICE_ROLE_KEY`, usada pelo worker de ingestão para ler o Log bruto no Storage
    (ticket #12);
  - `ANTHROPIC_API_KEY` e `VOYAGE_API_KEY`, do worker de diagnóstico (ticket #22); a
    `VOYAGE_API_KEY` também na API, para a busca da Base de conhecimento (ticket #23).
- [ ] `MAIL_FROM` com um remetente de domínio verificado.
- [ ] Gerar o domínio público da `api` (porta 8080) e apontar `DOCTOR_API_URL` do site para ele.
- [ ] Conferir no log de cada worker `consumindo N filas do RabbitMQ` e, no do `scheduler`, os
      jobs a cada minuto. Fazer uma Importação de ponta a ponta.
- [ ] Desligar o Dokploy: apagar o serviço Docker Compose do Doctor e os domínios dele.

## Serviços externos no GCP (continuam)

- [ ] Vertex AI (provedor alternativo de IA, ticket #22): ativar a API no projeto, dar
      `roles/aiplatform.user` à conta de serviço do worker de diagnóstico, definir
      `GCP_PROJECT_ID` nas variáveis compartilhadas e confirmar que `gemini-2.5-pro`,
      `gemini-2.5-flash` e `text-embedding-005` estão disponíveis em southamerica-east1.
- [ ] Teste do conector GCP (ticket #15) em staging, contra um projeto de teste com logs
      sintéticos: comparar a contagem do Logging com os Eventos gravados, com uma Sincronização
      por minuto.
- [ ] Agente local (#39): publicar a imagem `aid-agent` no registro (`ghcr.io/jayv-coder/aid-agent`)
      a cada release; gerar a CA de agentes e a chave de release (Ed25519) nas variáveis
      compartilhadas (`AGENT_CA_KEY`, `AGENT_CA_CERT`) e definir `AID_PUBLIC_API_URL` e
      `AID_AGENT_RELEASE` na API; decidir se o mTLS no balanceador entra (ADR-0015). Testar com um
      SAP de homologação do piloto: usuário técnico com o mínimo privilégio de
      `docs/operations/agente.md`, a função `Z_AID_…` de SLG1/SM58 e a biblioteca RFC numa imagem
      derivada; rodar o agente 2 h sem rede e conferir o reenvio sem duplicar.
- [ ] Alertas (#41): gerar as chaves VAPID ([alertas.md](alertas.md)) e pôr a privada em
      `VAPID_PRIVATE_KEY` e a pública em `VAPID_PUBLIC_KEY`; conferir `SMTP_URL` no `notifier`;
      criar um app do Slack com Incoming Webhook e um webhook do Teams (Workflows) de teste; medir
      no celular do plantão (Android e iPhone 16.4+ com o PWA instalado) que o push de um
      Incidente crítico em prd chega em menos de 60 s.
- [ ] Webhooks (#42): cadastrar um webhook de teste apontando para um receptor do piloto (ou um
      RequestBin HTTPS), conferir a assinatura com o exemplo de docs/api/webhooks.md e o
      "Reenviar"; conferir que o egress do serviço sai com o IP esperado (a guarda de SSRF confere
      o IP; o firewall é a segunda camada).
- [ ] Jira (#43): criar o app OAuth 2.0 (3LO) da plataforma em developer.atlassian.com, com os
      escopos de [itsm.md](itsm.md) e a callback `<APP_URL>/doctor/tickets/jira` (`APP_URL` é a
      origem do site, ADR-0023); pôr o Client ID e o secret em `ATLASSIAN_CLIENT_ID` e
      `ATLASSIAN_CLIENT_SECRET`. Testar com um site Jira de teste: conexão, chamado manual e por
      Regra (uma vez só), webhook dinâmico (conferir se chega e se renova), status `done` e
      comentários com `#doctor` e `#jira`.
- [ ] ServiceNow (#44): numa instância de teste (PDI), registrar o app OAuth com Client
      Credentials e o usuário de integração (`itil`), conectar em Chamados (ITSM), criar a
      Business Rule de [itsm.md](itsm.md) com o endereço mostrado e conferir: incident de um
      Diagnóstico com Sistema "SAP" no grupo mapeado, "Indeterminado" no grupo padrão, uma vez só
      (à mão e por Regra), e o status Resolvido voltando ao Incidente.
- [ ] Perfis de IA (#45): habilitar o Vertex AI em `southamerica-east1` e conferir que a conta de
      serviço do `worker-diagnosis` e da API tem `roles/aiplatform.user`; forçar o job `ai-verify`
      e ver `ok` em `doctor.ai_profile_checks` para `standard` e `br_region`; trocar uma
      Organização de teste para `br_region` e conferir nos logs que todo `ai.egress` do período é
      de `southamerica-east1` (o critério do ticket), o reindex da Base e o alerta
      `IA fora da região do perfil` (forçando um `ai.egress_blocked` num ambiente de teste).
      Dedicado: só com capacidade contratada ([ia-perfis.md](ia-perfis.md)).
- [ ] Modelo local (#46): com o piloto que pedir o modo air-gapped, subir vLLM com um 70B
      quantizado na rede dele ([ia-local.md](ia-local.md)), pôr o bloco `llm` na config do agente,
      ligar com `doctor.set_local_ai` e conferir um Diagnóstico híbrido atendido pelo agente sem
      nenhum `ai.egress` da Organização; desligar o servidor e conferir que o Diagnóstico sai só
      com as Regras.
- [ ] Modelos menores (#47): com as chaves de produção (custo de chamadas reais, aprovar antes),
      rodar as variantes de [avaliacao.md](avaliacao.md#modelos-menores-e-roteamento-47) no dataset
      rotulado, por perfil (`standard` e `br_region`), publicar a tabela do `compare` com a
      recomendação e, se alguma passar no critério (custo ≥ 30% menor, perda ≤ 2 p.p.), mudar
      `LLM_ROUTING` no Railway.
- [ ] Correlação entre sistemas e enriquecimento (#40): com o piloto, montar o Mapa do fluxo real
      (campos de cada sistema e transformações) e conferir na Timeline as raias numa Execução;
      criar o Conector OData do S/4 (ou ECC pelo gateway/BTP) com usuário técnico só de leitura em
      `API_SALES_ORDER_SRV`, ou usar o Conector Salesforce, e conferir o Diagnóstico de um 504 com
      o pedido criado ("não reenviar"). Conferir que o serviço OData do cliente resolve para IP
      público (a guarda de SSRF recusa rede interna).
- [ ] Decidir e montar a identidade de plataforma por Organização, que liga o modo sem chave
      (`impersonation`) do conector GCP (ver `docs/operations/conectores.md`).

## Supabase hospedado (exige aprovação na hora, ADR-0009)

- [ ] `scripts/apply-doctor-migrations.py --check` e, na janela combinada, `--apply`. As migrações
      criam o schema `doctor`, o bucket `doctor-raw-logs` e as políticas dele em `storage.objects`.
- [ ] Extensão `vector` (pgvector, ticket #23): a migração da Base de conhecimento a cria no
      schema `extensions`. Instalar extensão no projeto compartilhado exige aprovação na janela;
      conferir antes se o jayv-coder já a usa. A busca usa `hnsw.iterative_scan` (pgvector ≥ 0.8):
      conferir a versão (`select extversion from pg_extension where extname = 'vector'`).
- [ ] Conector Salesforce (#37): criar a Connected App na org do cliente (JWT Bearer com
      certificado, usuário de integração pré-autorizado, escopo `api`/`refresh_token`) e testar
      contra uma org real (sandbox primeiro): fontes, Checkpoint, a pausa a 80% do limite e a
      mensagem de EventLogFile numa edição sem Event Monitoring.
- [ ] SAP (#38): conferir os presets de importação com exportações reais da SM58, SLG1 e WE02 do
      cliente (os nomes de coluna variam por idioma e layout de ALV); testar o conector do
      Integration Suite numa subconta BTP (service key do plano `api` com `MonitoringDataRead`).
- [ ] Relatório técnico (#32): conferir o PDF gerado no Railway (fontes e acentos, imagem com
      `SYSTEM_PACKAGES`); `APP_URL` da API e do `notifier` apontando para a origem do site
      (ADR-0023: o link compartilhável usa `{APP_URL}/doctor/shared#…`, e os alertas, webhooks e
      chamados, `{APP_URL}/doctor/incidents/<id>`); o bucket `doctor-reports` é criado pela
      migração no projeto compartilhado.
- [ ] Piloto (#35): habilitar o GitHub Pages (Settings → Pages → GitHub Actions) para a
      documentação da API; criar a Organização piloto, informar `mttr_baseline_minutes`, configurar
      o Conector GCP, importar os 100+ incidentes e dar o treinamento ([roteiro](../pilot/README.md));
      aplicar o SUS e preencher `docs/pilot/report.md` com `scripts/pilot_report.py`.
- [ ] Observabilidade (#34): preencher `alert_emails` e `oncall_webhook_url` (canal de plantão)
      nas variáveis do Railway; conferir o primeiro trace de ponta a ponta via OTel e a CPU do
      Supabase no dashboard (Metrics API com a chave de serviço do projeto compartilhado);
      disparar um alerta de teste por canal. A decisão entre a observabilidade do Railway e um OTel
      externo, e o destino das métricas de plataforma, são a pendência da ADR-0027.
- [ ] Carga e backup (#33): rodar `make load:*` em staging e preencher a tabela de Resultados de
      `capacity.md` (um ticket por meta não atingida); habilitar o PITR no projeto (add-on, decisão
      com o jayv-coder) e fazer o drill de `runbooks/restore.md`, registrando RTO e RPO; definir
      com o jayv-coder a fatia de clientes do Supavisor (`supavisor_client_budget`) e o
      `pool_size`; o backup do Storage no GCS fica como pendência da ADR-0027 (destino fora do GCP
      a definir).
- [ ] Cotas (#31): `AID_LLM_PRICES` no worker de diagnóstico (tabela oficial de preços por modelo)
      para o custo estimado; a variável `SMTP_URL` também no worker de diagnóstico (avisos de
      Cota); conferir os limites do plano piloto com o cliente antes de ligar a imposição.
- [ ] Avaliação (#30): ≈ 40 casos reais anonimizados do cliente piloto, com autorização, rotulados
      por especialista (`python -m aid_evaluation label`); `tests/evaluation/prices.json` com a
      tabela oficial de preços; `ANTHROPIC_API_KEY` e `VOYAGE_API_KEY` como segredos do repositório
      para a avaliação semanal; rodar `make eval-hybrid` e publicar o relatório com o híbrido.
- [ ] LGPD (#29): revisão jurídica dos modelos em `docs/lgpd/` (DPA, RIPD, transferência
      internacional, resposta a incidentes) e preenchimento dos campos entre colchetes; conferir a
      região do projeto Supabase na lista de subprocessadores. Depois de cada exclusão total no
      ambiente real, rodar `scripts/verify_tenant_deleted.py`.
- [ ] Auditoria (#28): conferir, no projeto real, os nomes das ações de MFA em
      `auth.audit_log_entries` (o mapeamento em `doctor.import_auth_events` usa `login`, `logout`,
      `factor_*` e `mfa_code_login`) e se o projeto grava o IP nesses eventos.
- [ ] Segurança (#27): rodar os Advisors do Supabase (security e performance) no projeto e conferir
      que assinar `doctor.diagnoses` de outra Organização pelo Realtime não entrega eventos (o CI
      sobe sem Realtime). Ver `docs/security/isolamento-e-asvs-l2.md`.
- [ ] Diagnóstico (#24): a Cota de IA ainda libera tudo (`ai_allowed` no worker de diagnóstico); o
      controle de consumo entra com o #31 (`usage_records`, `usage_llm`).
- [ ] Schema `coder` (ADR-0022): a migração `20261112100000_coder_schema.sql` foi aplicada em
      produção pelo deploy de `JayV-Coder/supabase` em 13/11/2026 (tabelas do app em `coder`, views
      em `public`). Conferido só na stack local (testes pgTAP e o upsert do app pela view) e por
      leitura anônima em produção. Falta conferir com uma conta real no app do jayv-coder e no
      site: sincronização, chat, uso e Painel.
- [ ] SSO (#48): plano Pro no projeto, SAML ligado no Auth, token da Management API na variável
      compartilhada `SUPABASE_ACCESS_TOKEN` e `SUPABASE_PROJECT_REF` (passo a passo em
      `docs/operations/sso.md`). Afeta o jayv-coder: janela combinada.
- [ ] Rodar `python -m aid_knowledge.global_seed` (com `SUPABASE_DB_URL` e `VOYAGE_API_KEY`) depois
      das migrações, para gravar a Base global v1 com embeddings.
- [ ] Confirmar que nenhum Custom Access Token Hook está ativo e ativar
      `doctor.custom_access_token_hook`.
- [ ] Incluir as URLs do app web nas URLs de redirecionamento do Auth.
- [ ] Confirmar que o Realtime está ligado no projeto. A migração do ticket #16 só acrescenta
      `doctor.connectors` à publicação `supabase_realtime`, que é do projeto inteiro: conferir
      antes que a publicação não é `FOR ALL TABLES` e o que o jayv-coder já publica.
- [ ] Confirmar que o schema `doctor` **não** está em "Exposed schemas" da API de dados
      (PostgREST). `anon` executa as funções do token de ingestão (ticket #12), e expor o schema
      deixaria chamá-las sem passar pela validação da API. O worker valida de novo, mas a porta
      certa é só a API.

## App no site (ADR-0023)

- [ ] No site da JayV, definir `DOCTOR_API_URL` com o domínio público da API.
- [ ] Na API e no `notifier`, `APP_URL` passa a ser a origem do site: os links levam a `/doctor/…`.
- [ ] No app OAuth do Jira, trocar a callback para `<APP_URL>/doctor/tickets/jira`.

## Leituras diretas no Supabase (ADR-0026)

- [ ] Aplicar `20261119100000_doctor_read.sql` (na janela combinada, com `apply-doctor-migrations.py`).
- [ ] Em Settings → Data API → "Exposed schemas", acrescentar `doctor_read` (sem tirar nada e
      **sem** `doctor`).
- [ ] Conferir no log HTTP da `api` que `GET /me`, `GET /dashboard` e `POST /incidents/search` sem
      termo deixaram de chegar.
