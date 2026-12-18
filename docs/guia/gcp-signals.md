# GCP signal thresholds (Cloud Run metrics)

The signal rules (delivery 6) read the `soren.service_metrics` aggregates that the
`gcp_monitoring` connector (delivery 5) writes, one point per service and closed window, and
open an incident when a signal stays over its threshold for the whole window. The rules live
in `packages/diagnosis-engine/src/soren_diagnosis_engine/signals.py`; this document mirrors
them. A test reads the two and fails if they diverge.

**Defaults not calibrated.** The numbers below are the member's decision of 2026-12-17 and
the tech lead's proposal; nothing here was measured in a real environment. Calibrate with
real data before taking to a customer.

## What the points say

- One point per service and closed window, only when the Monitoring answered with a series: a
  window without calls produces **no row** (never a zero-filled one).
- `request_count` sums every response code; `error_count` exists only when there were 5xx
  (absent means 0 when `request_count` exists) and **includes** the 504; `timeout_count` is
  the 504 only; `latency_p95_ms` is the maximum between revision series (a conservative upper
  bound of the service percentile).
- Because "the service stopped" is never deduced from an absent row, the outage signal also
  needs to know that the connector is alive (see below).

## Signals, defaults, and when each one fires

`n` is `ceil(minutes * 60 / bucket_seconds)` closed buckets ending at the watermark (never
fewer than one). Sums and averages read `source = 'monitoring'` rows only. A missing bucket
counts as zero calls.

| Signal | On by default | Defaults (accepted range) | Fires when |
|---|---|---|---|
| `latency` | yes | `p95_ms` 2000 (100 to 600000), `minutes` 10 (5 to 120), `min_requests` 10 (1 to 100000) | **every** one of the `n` buckets has `latency_p95_ms > p95_ms`, and the `request_count` sum in the window is >= `min_requests` |
| `errors` | yes | `threshold_pct` 5 (1 to 100), `minutes` 10 (5 to 120), `min_requests` 10 (1 to 10000) | `request_count` sum >= `min_requests`, and 100 x `error_count` sum / `request_count` sum > `threshold_pct` |
| `timeout` | yes | `count` 3 (1 to 1000), `minutes` 10 (5 to 120) | `timeout_count` sum >= `count` |
| `stopped` | **no** | `minutes` 30 (15 to 1440) | the service had `request_count > 0` in some bucket of the previous 7 days, and the window sum is 0 (no row, or rows with only zeros) |
| `volume` | **no** | `min_requests` and/or `max_requests` (1 to 100000 each), `minutes` 10 (5 to 1440) | the `request_count` sum is outside `[min_requests, max_requests]` |
| `backlog` (no collector yet) | yes | `oldest_unacked_seconds` 300 (60 to 86400) | `oldest_unacked_seconds` is above the limit in the most recent bucket |

- `minutes` shorter than a bucket is one bucket. `volume` cannot be enabled without at least
  one limit; with both, `min_requests < max_requests`.
- A volume sum below the minimum **does not fire when `stopped` is enabled**: zero is a stop,
  not a volume dip. A window without calls never reads as a volume breach either.
- `latency` and `errors` never open with a sample below the floor: not with 3 slow calls.
- The evaluation reads only the window that ends at the watermark: a historical violation
  read on the backfill never opens an incident after the fact.

## The first breach

`streak_start` is the `bucket_start` of the first bucket of the continuous violating streak,
looking back at most 6 h: latency counts every bucket above the limit, errors and timeout the
buckets that contributed, volume every bucket outside the range. When a sum-based signal
fires with no single bucket carrying the run, the streak begins with the window itself. It
seeds the incident's first breach, and for `stopped` the caller counts how long the service
has been stopped from it.

## Severity (the member's decision of 2026-12-18, option B)

| Signal | Base | `high` when | `critical` when |
|---|---|---|---|
| `errors` | high | (it already is) | rate >= 25% with at least 50 calls in the window |
| `stopped` | high | (it already is) | stopped for >= 4 x the configured minutes (120 in the default) |
| `timeout` | medium | 10 or more in the window | never |
| `latency` | medium | p95 >= 3 x the limit (6 s in the default) | never |
| `volume` | medium | above `3 x max`, or below `min / 3` (and above 0) | never |
| `backlog` | medium | >= `3 x` the limit (15 min) | >= `12 x` (60 min) |

Outside `prd` (any environment that is not `prd`, not only dev and hml) the level is capped
at `NON_PRODUCTION_CEILING` (`medium`), applied after the magnitude logic and before the
previous severity is taken: the 25% error rate and the 4 x stop still happen, but the label
stays `medium`, and an open incident is never downgraded by the cap. In `prd` the level
climbs one step, capped at `high`: `critical` comes only from the magnitude, never from
"is production", because critical pierces the quiet hours and asks for an AI diagnosis (a
paid call). The severity only rises automatically, and a manual downgrade is never undone.

**Defaults not calibrated**: the 25%, 3 x, 4 x, and 50 calls numbers are a starting guess,
not a measurement.

## Practical effect with the defaults

- **They alert only in `prd`:** with the default `incident` rule (alerts from `high` up),
  no signal incident alerts outside `prd` (the cap keeps everything at `medium` or below).
  The incident still opens and shows on the screens normally. In `prd`, `errors` and
  `stopped` (when on) are born `high`, and `latency`, `timeout`, `volume`, and `backlog`
  climb from `medium` to `high`: all alert.
- **Outside `prd` there is never a `critical` signal incident:** quiet hours are never
  pierced there and no automatic AI diagnosis is requested (the AI stays available on
  demand). The real magnitude stays visible on the screens: observed value, peak, series.
- **A custom rule with a `medium` minimum still receives** outside `prd`, with the capped
  severity. Accepted consequence: with such a rule in `dev`/`hml`, both the incident and
  the `error_rate` sweep can alert (RF15 dedups only when the sweep alerted first).
- **`error_rate` keeps alerting in `dev`/`hml`:** the RF14 skip applies only to `prd`
  Integrations with an open `SIGNAL_ERRORS` incident; in `prd` it keeps skipping.
- Worst case time to alert: the sustained window (10 min) + the metric lag (up to 2 min,
  read with 5 min of slack) + the connector read cycle (up to 5 min) + the evaluation cycle
  (up to 5 min), about **25 minutes** after the problem starts. The product never promises
  real time.

## Coverage

Only Cloud Run has a metrics collector. Cloud Functions gen 2 runs on Cloud Run and shows up
as `cloud_run_revision`, so it is covered as Cloud Run (to confirm in a real project).
Cloud Functions gen 1, GKE, Apigee, and Pub/Sub get no new signals in this phase: the 12
error rules over the logs keep covering them, and the remaining collectors are delivery 9.

**Not tested against real GCP.** The Monitoring response format, the metric lag, and the
quotas have only been checked by simulation; the fixtures follow the official documentation.
