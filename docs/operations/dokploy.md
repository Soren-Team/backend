# Backend on Dokploy

The backend runs on a VPS with Dokploy, on Hostinger, in the same Brazilian region as the
database ([ADR-0031](../adr/0031-backend-on-dokploy-and-site-on-railway.md)).
The site stays on Railway ([railway.md](railway.md)) and the database is the Supabase dev/QA
project ([environments.md](environments.md)).

The deployment is [infrastructure/dokploy/docker-compose.yml](../../infrastructure/dokploy/docker-compose.yml):

| Service | What it is | Network |
|---|---|---|
| `api` | the API (`soren_api.main:app`) | domain in Dokploy, container port 8080 |
| `worker-ingestion`, `worker-correlation`, `worker-diagnosis`, `worker-connectors`, `worker-notifier`, `worker-relay` | one per worker: each consumes the queues of its topics and answers the scheduler routes | compose network only |
| `scheduler` | the scheduler jobs, every minute (`python -m soren_worker.scheduler`) | compose network only |
| `rabbitmq` | the broker, with the named volume `rabbitmq-data` on `/var/lib/rabbitmq` | compose network only |

All Python services come from `infrastructure/docker/python.Dockerfile`, with `PACKAGE` and `APP`
as build arguments. Only `worker-diagnosis` gets the PDF libraries of the technical Report
(WeasyPrint), and it has its own image tag.

**The file is checked twice:** `tests/operations/test_dokploy.py` compares it with the code
(a service per worker that consumes a topic, the scheduler routes, the named volume), and CI runs
`docker compose config`, which catches a broken YAML, an unknown key or a missing required
variable.

## Before the first deploy

The database must already be there: `supabase db push` against the dev/QA project, the Custom
Access Token Hook on, and the login tested ([environments.md](environments.md)). The backend does
not create the schema.

## Create the service

Labels below are from the Dokploy documentation (Docker Compose, Domains, Volume Backups).

1. In Dokploy, **Create a new project**.
2. **Create a new service → Compose**, with Compose Type **Docker Compose**. Not Stack: the file
   uses `build`, which Stack does not support.
3. Provider type **GitHub** (or **Git**), repository `Soren-Team/backend`.
4. Select the branch (below) and set the **Compose Path** to
   `infrastructure/dokploy/docker-compose.yml`. Save.
5. Open the **Environment** tab and paste the names from
   [infrastructure/dokploy/.env.example](../../infrastructure/dokploy/.env.example), with the
   values. Dokploy writes them to a `.env` file next to the compose file, and it does **not**
   inject them into the containers: they arrive because the compose reads every one of them
   through `${...}`. A name that is missing there stops the deploy with the message from the
   compose (`set RABBITMQ_PASSWORD`, for instance).
6. Open the **Domains** tab, **Add Domain**, for the `api` service: **Host** is the API domain,
   **Container Port** `8080`, **HTTPS** on, **Certificate Provider** `Let's Encrypt`. Point the
   DNS A record of that host to the VPS address first, or the certificate fails.
7. **Deploy**.

Domains on a Docker Compose app are applied as Traefik labels, so a change there needs another
deploy. Nothing else has a domain: RabbitMQ, the workers and the scheduler are reachable only on
the compose network.

## Variables

Names only are in the repository; the values live in the Environment tab. The ones marked
required stop the deploy when absent (`${NAME:?...}` in the compose).

| Variable | Where the value comes from | Which service |
|---|---|---|
| `SUPABASE_URL` | dev/QA project URL | api and workers (also builds `SUPABASE_JWT_ISSUER`) |
| `SUPABASE_PUBLISHABLE_KEY` | Dashboard → Settings → API Keys | api |
| `SUPABASE_DB_URL` | Dashboard → Connect: transaction pooler, port 6543 | api and workers |
| `SUPABASE_SERVICE_ROLE_KEY` | Dashboard → Settings → API Keys → secret key | ingestion and diagnosis |
| `APP_URL` | the site origin, no trailing slash (`https://soren.dev`) | api and notifier |
| `API_PUBLIC_URL` | the API domain from the Domains tab, no trailing slash | api and notifier |
| `HMAC_MASTER_KEY` | `openssl rand -hex 32`. **Keep it:** changing it invalidates the business References already stored | api and ingestion |
| `RABBITMQ_PASSWORD` | `openssl rand -hex 24` | RabbitMQ and every worker |
| `SMTP_URL`, `MAIL_FROM` | the e-mail provider (#134) | api, diagnosis and notifier |
| `ANTHROPIC_API_KEY`, `VOYAGE_API_KEY` | Anthropic and Voyage. Without them the Diagnosis runs on the Rules and the Base answers by text | diagnosis (Voyage also on the api) |
| `LLM_ROUTING`, `LLM_PRICES` | optional JSON ([ADR-0020](../adr/0020-roteamento-de-modelo-e-sem-fine-tuning.md)) | diagnosis |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT` | push keys ([alertas.md](alertas.md)) | api (public) and notifier (private) |
| `ATLASSIAN_CLIENT_ID`, `ATLASSIAN_CLIENT_SECRET` | Jira OAuth app ([itsm.md](itsm.md)); callback `<APP_URL>/app/tickets/jira` | api and notifier |
| `AGENT_CA_KEY`, `AGENT_CA_CERT` | the agent mTLS CA ([agente.md](agente.md)) | api |
| `SUPABASE_ACCESS_TOKEN`, `SUPABASE_PROJECT_REF` | SSO ([sso.md](sso.md)) | notifier |
| `GCP_PROJECT_ID` | GCP Logging and Vertex AI, still external services | diagnosis (and the api log exporter) |
| `LOG_LEVEL`, `RATE_LIMIT_PER_MINUTE` | defaults `INFO` and `120` | api and workers |

`SOREN_WORKER_URL`, `SOREN_ATLASSIAN_REDIRECT_URI` and `SUPABASE_JWT_ISSUER` are derived inside
the compose; they are not variables to fill in.

## Firewall

The VPS needs `22` (SSH), `80` and `443` (Traefik), plus `3000` while the Dokploy panel is
reached by `IP:port`. Nothing else: no service publishes a port (`ports`), so RabbitMQ `5672` and
every worker `8080` are reachable only inside the compose network. Once a domain serves the
panel, close `3000`.

## Which branch

| Situation | Branch |
|---|---|
| first test, before the rename stack merges | `feat/backend-on-dokploy`, the branch of this PR: it carries the `soren_*` packages and the `SOREN_*` variable names the compose uses |
| after #135 and #136 merge | `main` |

`main` still carries the old `aid_*`/`AID_*` names, so the compose's variable names would not
reach the code: publish it only after the rename lands.

## Check the health

1. **Deployments**: the last 10, with the build log. A failed build stops there.
2. **Logs**: the API prints the uvicorn start, each worker prints the queues it consumes
   (it logs the number of queues it consumes), the scheduler prints one line per job, every
   minute.
3. **Monitoring**: CPU, memory, disk and network per service.
4. The API answers `https://<API domain>/healthz` with `200`; `/readyz` also checks the database.
5. A worker that cannot reach RabbitMQ answers `503` on `/healthz` and reconnects alone when the
   broker is back.

The healthcheck of each service is a Python probe of `/healthz` (`python:3.12-slim` has no curl).
Docker restarts a container that exits (`restart: unless-stopped`), **but it does not restart a
container that is running and unhealthy**: the probe marks it unhealthy in `docker ps` and in
Dokploy monitoring, and the service still answers. The scheduler has no probe: it has no port,
and its health is visible in the log.

## Logs

Every service writes JSON to stdout, which Dokploy collects in the **Logs** tab. The Docker
`json-file` driver keeps at most 3 files of 10 MB per container, so a noisy worker cannot fill
the disk.

## Back up the RabbitMQ volume

Queues and their messages live in the named volume `rabbitmq-data`. In Dokploy, the volume of a
compose service is named `<service>_rabbitmq-data`, where `<service>` is the name Dokploy gave
the compose app.

1. **Volume Backups → Create**: give it a name, a schedule in cron (`0 3 * * *`), an S3
   destination, the Service Name and the Volume Name. Turn **off** Container during the backup:
   RabbitMQ writes to the volume all the time, and a copy taken while it runs can be inconsistent.
2. **Restore Volume**: choose the destination, the backup and the target volume. The volume must
   not exist when the restore starts, so stop the stack, remove the volume and restore before
   starting it again.

A lost volume costs the messages in flight, not the product data: every message comes from the
outbox in the database ([outbox.md](outbox.md)), which keeps its own rows until the broker
confirms them.

## Roll back

Dokploy keeps the last 10 deployments of the app. To go back to an earlier state: **General →
Source**, set the commit or the branch the previous deploy used, and **Deploy**. The automatic
rollback based on health checks is a Docker Stack (Swarm) feature and needs `curl` in the image,
so it does not apply to this compose.

## What is not here

Left out on purpose, as in the Railway deployment it replaces: Cloud Monitoring metrics, the
Storage backup in GCS, tracing (OTEL is off) and the dedicated AI profiles that need Vertex AI.
They are reviewed in [ADR-0027](../adr/0027-fim-do-caminho-gcp.md).

## Pending

1. **Second proxy:** `SOREN_TRUSTED_PROXY_HOPS` is `1` (Traefik only). With Cloudflare or another
   proxy in front, set it to `2`, or the audit records the proxy address as the client address.
2. **`DB_POOL_SIZE=5`** was chosen when the database was far from the compute; now both are in
   the same region, so the value can be revisited ([capacity.md](capacity.md)).
3. **Backups:** the volume backup needs an S3 destination configured in Dokploy.
