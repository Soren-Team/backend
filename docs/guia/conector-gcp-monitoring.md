# GCP Monitoring connector (Cloud Run)

The Monitoring connector (provider `gcp_monitoring`) reads the Cloud Monitoring metrics of
the customer's project and writes one aggregate per service and window into
`soren.service_metrics`: request count, errors, timeouts (504) and latency at p50 and p95.
It reads, it never opens an incident and it never calls the AI.

The customer grants one extra role. The same Service Account key of the logs connector
(`soren-reader`) is used, with the `https://www.googleapis.com/auth/monitoring.read` scope;
the credential has to be pasted again into this second connector (each connector keeps its
own credential in the vault and its own checkpoint).

1. In the customer's GCP project, enable the **Cloud Monitoring API**
   (`monitoring.googleapis.com`) and grant `roles/monitoring.viewer` to the `soren-reader`
   Service Account; it includes the `monitoring.timeSeries.list` permission.
2. In Soren: **Connectors → Add**, provider **Google Cloud Monitoring**. The wizard has the
   same four steps as the logs connector: project, credential, filters (Cloud Run services,
   window of 5/15 min, history of 24 h or 7 days, with a preview) and activate.

## How it reads

- Three queries per window: `run.googleapis.com/request_count` (DELTA, `ALIGN_DELTA`,
  `REDUCE_SUM`, grouped by service and response code) and `run.googleapis.com/request_latencies`
  at `ALIGN_PERCENTILE_50` and `ALIGN_PERCENTILE_95`, reduced between revision series with
  `REDUCE_MAX`. The maximum between revisions is a **conservative upper bound** of the service
  percentile: it can read higher than the true p95 of the service. That is deliberate and it
  is the price of one query per service instead of one per revision.
- A metric takes up to 120 s to become visible (doc): the read goes up to now minus 5 minutes
  and delivers closed windows only. When it resumes, the last two windows are reread; the
  upsert makes the repetition harmless. The initial backfill reads in windows of at most
  6 hours.
- Quota and price: the Monitoring read quota is not published in the documentation, and the
  read price is unconfirmed. The defaults are conservative and configurable: 30 requests per
  minute, a ceiling of 60 API calls per Sync (it interrupts with a warning instead of
  insisting), 429 (`RESOURCE_EXHAUSTED`) treated as a rate limit.
- Errors: a 403 says whether the Cloud Monitoring API is disabled or which role is missing;
  401 is auth; 400/404 invalid; 5xx and network failures transient. The credential never
  appears in a message.

**Not tested against real GCP.** The shape of the real responses, the quotas and the
permissions can differ from the simulation; the fixtures follow the official documentation.

## Scope

- Cloud Run only in this delivery. Cloud Functions gen 2 is seen as Cloud Run; the other app
  types come later (see `gcp-app-types.md`).
- The connector does not detect anything yet: the rules that read `soren.service_metrics`
  are a later delivery.
