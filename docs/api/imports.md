# Importação manual

Exigem `Authorization: Bearer <JWT do Supabase Auth>` e Organização ativa. Todo Papel lista. Importar é de Owner, Admin e Analyst, sem exigir MFA, conforme a linha "Importar logs" da matriz do ticket #6. O banco confere de novo o Papel, lido da tabela.

| Rota | Efeito |
|---|---|
| `GET /api/v1/imports` | As 50 Importações mais recentes da Organização ativa |
| `POST /api/v1/imports` | Cria a Importação → `201 { id, status, error, duplicate_of }` |
| `POST /api/v1/imports/{id}/upload-url` | URL assinada para subir o arquivo de uma Importação `pending` → `200 { upload_url }`; pode ser repetida para reenviar |
| `POST /api/v1/imports/{id}/complete` | Confere o arquivo no Storage e enfileira o processamento → `200` com a Importação |
| `GET /api/v1/imports/{id}/rejections` | As linhas recusadas em CSV (`linha,motivo`, na ordem do arquivo), para corrigir e importar de novo. O motivo é do worker, sem o conteúdo da linha |
| `GET /api/v1/imports/mappings/{integration_id}` | O mapeamento de colunas da Integração (`columns`: campo do Contrato de evento → coluna do arquivo) e, em `fields`, os nomes que cada campo reconhece sem mapeamento |
| `PUT /api/v1/imports/mappings/{integration_id}` | Owner, Admin ou Analyst. `{ "columns": { "timestamp": "Data/Hora", … } }` vale para as próximas Importações da Integração; `{}` volta à detecção pelo nome. Campo fora do contrato → `422` |
| `POST /api/v1/imports/mapping-suggestion` | Owner, Admin ou Analyst. `{ "columns": [<cabeçalho do arquivo>] }` → a sugestão pelo nome de cada coluna |

Fluxo:

1. O navegador calcula o sha256 do arquivo e chama `POST /imports` com `{ integration_id, filename, size_bytes, sha256 }`.
2. A Importação pode nascer `rejected` por quatro motivos:
   - extensão fora de `.json`, `.ndjson` e `.csv`: "Formato não permitido";
   - arquivo vazio;
   - arquivo acima de 50 MB;
   - mesmo sha256 já importado na mesma Integração: "Arquivo já importado nesta Integração", com `duplicate_of`.
3. Se não for recusada, nasce `pending`, já com um Log bruto que vence em 1 dia. O navegador pede a URL assinada (`upload-url`) e sobe o arquivo direto no Storage, com `PUT`, sem passar pela API, para `soren-raw-logs/{tenant_id}/imports/{import_id}/upload.{formato}`. O nome original fica só no banco, então acento e espaço não chegam à chave do Storage. Se o upload nunca terminar, a retenção (ticket #29) apaga o que tiver chegado.

   A URL tem rota própria porque o Storage confere a política de upload na conexão dele. Ele só enxerga a Importação depois do commit, e com `Idempotency-Key` a criação fica numa transação ainda aberta.
4. `POST /imports/{id}/complete`: a API lê os primeiros 64 KB do objeto com o JWT do Usuário, então as políticas do bucket valem. Ela confere:
   - os magic bytes: um binário renomeado é recusado;
   - o parse do começo: JSON começando por `[` ou `{`, a primeira linha do NDJSON como objeto, e o cabeçalho do CSV com `,`, `;` ou tab;
   - UTF-8 com ou sem BOM, ou Latin-1.

   Se o conteúdo não bater com a extensão, a Importação vira `rejected` com "Conteúdo não corresponde ao formato", e o objeto é registrado como Log bruto já vencido, para a retenção apagá-lo. Se bater, ainda confere a duplicidade de novo: duas abas podem subir o mesmo arquivo ao mesmo tempo, e a segunda a concluir vira duplicada. Não sendo duplicada, vira `uploaded`, o Log bruto passa a valer 30 dias e uma mensagem `ingestion.raw` vai para a outbox, tudo na mesma transação.
5. O worker de ingestão (`workers/ingestion`) consome `ingestion.raw`:
   1. confere o sha256 do Log bruto: se não bater, a Importação vira `failed` "Arquivo diferente do que foi enviado";
   2. lê linha a linha: NDJSON, JSON (lista ou objeto) ou CSV (`,`, `;` ou tab; UTF-8 ou Latin-1);
   3. sanitiza (`soren_security`) e mapeia para o Contrato de evento v1, aceitando nomes de campo comuns de SAP, Salesforce e GCP. Data sem fuso é tratada como horário de São Paulo;
   4. grava `soren.events` sem repetir Evento (`dedup_key`).

   As linhas que não viram Evento ficam em `import_rejections`, com o número da linha e o motivo, sem o conteúdo. No fim, a Importação vira `done`, com `total_lines`, `accepted`, `rejected`, `duplicates` e `secrets_removed`, e uma mensagem `correlation.requested` vai para a outbox. A mensagem pode chegar repetida:
   - Importação já encerrada é ignorada;
   - se outra entrega estiver processando, a nova espera o prazo de 6 minutos (renovado a cada lote) e volta pela fila;
   - a Importação que ficou em `processing` depois de uma queda é refeita sem duplicar.

   Erro de infraestrutura (banco, rede, Storage) faz a mensagem ser reentregue. Qualquer outro erro encerra a Importação como `failed`, com "Erro inesperado ao processar o arquivo. Importe de novo.". Uma linha ruim nunca derruba a Importação: vira rejeição.

   Campos técnicos (data, `execution_id`, `trace_id`) não passam pelo Sanitizer, porque uma data em milissegundos ou um número de IDoc passaria no Luhn e sumiria como "cartão". O resto do Evento (operação, erro, atributos) é sanitizado depois do mapeamento.

O tenant e o caminho no Storage nunca vêm do payload: campos extras viram `422`. No Storage, só quem importa lê o Log bruto, e só na pasta da Organização ativa. O objeto só entra no caminho de uma Importação `pending` da própria Organização.

## Erros (`application/problem+json`)

| Status | `code` | Quando |
|---|---|---|
| 401 | `unauthorized` | Token ausente, inválido ou expirado |
| 403 | `no_active_tenant` | Sem Organização ativa |
| 403 | `forbidden` | Papel não importa logs |
| 404 | `not_found` | Integração ou Importação inexistente (ou arquivada) nesta Organização |
| 409 | `import_not_pending` | `upload-url` ou `complete` numa Importação já concluída ou recusada |
| 409 | `upload_missing` | `complete` antes de o arquivo chegar ao Storage |
| 422 | `validation_error` | Corpo inválido |
| 422 | `invalid_filename` | Nome de arquivo com caminho ou caractere de controle |
| 503 | `storage_unavailable` | Storage fora do ar; tente de novo |

## Mapeamento de colunas (#11)

Sem mapeamento, o worker reconhece cada campo pelo nome da coluna, sem diferença de maiúsculas (por exemplo, `timestamp`, `data_hora` ou `data` para a data; `msgty` ou `level` para a severidade). Exportações com nomes próprios (`Data/Hora`, `Texto da mensagem`) precisam do mapeamento: ele põe a coluna escolhida no campo do contrato antes da detecção e vale para JSON, NDJSON e CSV. As colunas que sobram vão para `attributes`, com o nome em minúsculas.

Os campos mapeáveis são `timestamp`, `severity`, `operation`, `execution_id`, `trace_id`, `message`, `http_status` e `error_code`.
