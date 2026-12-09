# Agente local (SAP on-premises)

O agente coleta do SAP que não é alcançável pela internet: roda numa máquina da rede do cliente e só abre conexões de saída para a API. Decisões em [ADR-0015](../adr/0015-agente-local-so-de-saida.md); rotas em [docs/api/agents.md](../api/agents.md).

## Requisitos

- **Máquina:** Linux com Docker (ou Python 3.12), 1 vCPU, 512 MB de RAM e 1 GB de disco para a fila (cerca de 1 milhão de Eventos).
- **Rede:** saída HTTPS (443) para o endereço da API, direto ou pelo proxy da empresa (`HTTPS_PROXY`). **Nenhuma porta de entrada.** Para RFC, acesso da máquina ao servidor de aplicação SAP (porta 33NN, onde NN é o número da instância).
- **Relógio** sincronizado (NTP): requisições com mais de 5 min de diferença são recusadas.

## Instalação

1. Em **Conectores → Agente local → Adicionar**, escolha a Integração e o que o agente pode coletar. O token de registro aparece uma vez e vale 24 h.
2. Na máquina do agente, rode o comando mostrado:

   ```sh
   docker rm -f soren-agent >/dev/null 2>&1; \
   docker run --rm -v soren-agent:/var/lib/soren-agent ghcr.io/soren-team/soren-agent:latest \
     register --api https://api.exemplo.com.br --token soren_reg_… && \
   docker run -d --name soren-agent --restart unless-stopped -v soren-agent:/var/lib/soren-agent \
     ghcr.io/soren-team/soren-agent:latest run
   ```

   O registro gera uma chave Ed25519 nova, troca o token pelo segredo do agente e, só com o registro aceito, grava os dois no volume (`/var/lib/soren-agent`, arquivos 0600). O volume é a identidade do agente: guarde-o como guardaria uma chave.
3. Em até 5 min o card do agente fica **Conectado**, com a versão.

## Coletas

- **Pasta de exportações:** arquivos CSV, NDJSON ou JSON que um job do SAP grava numa pasta montada no contêiner (`-v /exports/sap:/exports/sap:ro`). Os formatos de SM58, SLG1 e status de IDoc são os da Importação manual ([docs/guia](../guia/)). Arquivo novo ou regravado é lido de novo; o `event_id` estável evita duplicar.
- **Status de IDoc via RFC:** `RFC_READ_TABLE` em `EDIDS` (ou `EDIDC`), só os campos de controle e status, a partir da última data e hora lidas, em páginas de `max_rows`. Até 20 páginas por rodada; o resto continua na rodada seguinte, do cursor salvo.
- **Função customizada `Z_SOREN_…`:** para SLG1 e SM58 sem exportação. Contrato: importa `IV_SINCE` (AAAAMMDDhhmmss) e devolve a tabela `ET_MESSAGES` com `TIMESTAMP`, `TYPE`, `ID`, `NUMBER`, `MESSAGE`, `OBJECT` e `EXTERNAL_ID`.

### Usuário técnico SAP (mínimo privilégio)

Usuário do tipo **Sistema** (sem login de diálogo), com:

- `S_RFC` com `RFC_TYPE = FUGR` e `RFC_NAME` só nos grupos de função usados (`SDTX` para `RFC_READ_TABLE` e o grupo da `Z_SOREN_…`), `ACTVT = 16`;
- `S_TABU_NAM` com `ACTVT = 03` e `TABLE = EDIDC, EDIDS` (leitura só dessas tabelas);
- nada de `S_TABU_DIS` amplo, `S_DEVELOP` ou perfis `SAP_ALL`/`SAP_NEW`.

As credenciais ficam só na máquina do agente, em variáveis de ambiente: `SOREN_SAP_ASHOST`, `SOREN_SAP_SYSNR`, `SOREN_SAP_CLIENT`, `SOREN_SAP_USER` e `SOREN_SAP_PASSWORD`. Datas e horas do SAP vêm no fuso do servidor: informe-o em `SOREN_SAP_TIMEZONE` (ex.: `America/Sao_Paulo`; padrão `UTC`).

### Biblioteca RFC

A imagem não traz biblioteca RFC: o NW RFC SDK tem licença da SAP, e o PyRFC foi descontinuado pela SAP. Para coletar por RFC, derive a imagem com o SDK que a sua empresa já licencia e uma biblioteca compatível com `pyrfc.Connection(...).call(função, **parâmetros)`. Sem ela, as coletas RFC registram erro no log e a coleta por pasta continua.

## Operação

- **Sem rede:** a coleta continua para a fila em disco (`buffer.sqlite3`). Quando a rede volta, o agente envia em lotes de até 500 Eventos e 900 KB, sem duplicar: os ids enviados ficam registrados por 14 dias, e a plataforma deduplica pelo `event_id`.
- **Lote recusado** pela plataforma (fora erro de rede, Cota esgotada ou revogação) vai para a tabela `rejected` da fila e aparece no log, sem travar o resto.
- **Revogar:** no card, **Revogar → Confirmar**. A próxima requisição do agente é recusada e ele para com o código 3.
- **Trocar a identidade** (máquina nova, suspeita de vazamento): **Novo token** no card e rode o comando mostrado. O registro gera chave nova; o fingerprint no card muda.
- **Atualização:** troque a imagem (`docker pull` e recrie o contêiner). Fora do Docker, como zipapp com `SOREN_AGENT_BINARY`, o agente baixa e aplica só a versão com assinatura válida da chave de release (`SOREN_AGENT_RELEASE_KEY`) e sai com o código 75 para o supervisor reiniciar.
- **Logs:** só contagens e erros de coleta; nenhum conteúdo de Evento.
