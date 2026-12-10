# Backend on Dokploy, site on Railway

The backend leaves Railway. The API, the six workers, the scheduler and RabbitMQ run on a VPS
with **Dokploy**, at Hostinger, in Brazil. Only the site stays on **Railway**, in the project
`Soren`. The database stays on the Supabase project, in `sa-east-1`
([ADR-0028](0028-banco-proprio-no-projeto-supabase-do-soren.md)).

This replaces the platform part of [ADR-0024](0024-railway-com-rabbitmq.md). The broker design
does not change: RabbitMQ with the outbox, one queue per topic, retries and a DLQ. What changes is
where it runs.

## Context

Railway was the only infrastructure since [ADR-0027](0027-fim-do-caminho-gcp.md): nine services,
per-service pricing. For a product with no pilot client yet, the cost of the whole backend on
Railway did not fit the budget "for now". The alternative was a VPS in Brazil, next to the
database, with a panel that deploys a compose file.

## Decision

- **Backend:** one compose file, `infrastructure/dokploy/docker-compose.yml`, on a Dokploy VPS.
  The API, one service per worker (`ingestion`, `correlation`, `diagnosis`, `connectors`,
  `notifier`, `relay`), the scheduler and RabbitMQ 4.1 with the named volume `rabbitmq-data`.
- **Site:** Railway, project `Soren` (`2c362a3c-ef54-4677-a174-f15269ac9e91`). It is the only
  Railway service left.
- **Only the API has a domain**, with HTTPS from Traefik. RabbitMQ, the workers and the scheduler
  publish no port: they are reachable only on the compose network, and the scheduler calls the
  workers by service name (`http://worker-<name>:8080`).
- **Each service carries only the secrets it already used.** The values live in the Dokploy
  Environment tab; the repository has the names and the compose reads each one through `${...}`.
- **Variables:** the `SOREN_*` names of the rename ([#127](https://github.com/Soren-Team/backend/issues/127)).
  The runbook is [docs/operations/dokploy.md](../operations/dokploy.md).

## Consequences

- **The broker is ours, on a single node, without a replica.** A confirmed message survives a
  broker restart, because the queues are in the volume, and the message being processed is
  delivered again. Losing the volume loses the queued messages but not the outbox, which stays in
  the database.
- **Backups are ours.** Dokploy backs the named volume up to an S3 destination, and a restore
  needs the volume removed first. Nothing backs the VPS up by itself.
- **No platform metrics or tracing.** Logs go to stdout and Dokploy collects them, with the JSON
  file capped at 3 x 10 MB per container. Metrics, tracing and the Storage backup in GCS stay out,
  as in [ADR-0027](0027-fim-do-caminho-gcp.md).
- **The site and the API are on different hosts.** The site renders on Railway, so a server-side
  read of Supabase or a call to the API crosses continents. Browser calls go straight to the API
  domain.
- **`.railway/railway.ts` described the backend on Railway and has to go.** Railway's IaC is
  experimental: `railway config apply` diffs the file against the **linked** environment and
  removes the resources the file does not declare. Left in the repository, one `apply` against
  the project where the site lives would try to remove the site. The file, its test and the
  workspace entry leave in their own change, after the compose test covers the same rules.
- **Dev/QA still runs in Brazil**, and production will be a separate Supabase project
  ([ADR-0028](0028-banco-proprio-no-projeto-supabase-do-soren.md)).

## Considered Options

- **Everything on Railway, as before:** the least work and no new server to operate, but it is the
  cost that was refused.
- **Everything on the VPS, the site included:** one host to operate and one region for the whole
  product. Left out because the site deploy on Railway already works and is being configured in
  its own change; it can be revisited.
- **The old Dokploy compose, which had Pub/Sub and the site:** it predates
  [ADR-0024](0024-railway-com-rabbitmq.md). It used the Pub/Sub emulator, which keeps everything
  in memory, and it deployed the site and the API together. Kept as reference only.
- **A managed broker** (CloudAMQP, for instance): one thing less to operate, but it crosses the
  continent again and adds a subscription.
