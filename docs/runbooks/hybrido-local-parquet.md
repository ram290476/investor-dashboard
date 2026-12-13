# Hybrido local Parquet collectors

Issue [#337](https://github.com/ram290476/investor-dashboard/issues/337). The 16 Parquet collectors can run on the Hybrido Mac mini and upload Parquet to the lake. AWS schedules stay on until `disable_hybrido_collector_schedules` is set to true in a later deploy. Do not `terraform apply` from a laptop.

**Hard cutover gate.** Do not set `disable_hybrido_collector_schedules` until Job Finished events are emitted to EventBridge from the local runs, or an equivalent trigger exists. Local runs skip `emit_job_finished`. That stalls `dashboard-build` (it publishes only when a Job Finished event left the dashboard pending), `status-feed` (`job:*`), and the rest of the AWS event chain (`trend-metrics`, extract, and the other `job:` rules). The approved write role is an S3 role. This repo does not add `events:PutEvents` to it. Turning the schedules off before that gate leaves `serving/dashboard.json` and `serving/status.json` stale.

A cost review measured the KMS request saving for this pipeline at about **$4 per month**. The ~$50 figure in the issue was high. The data key stays for the jobs image, the dead-letter queue, Lambda environment encryption, SSM parameters, the prefs table, and Scheduler payloads. Refreshing the expired AWS sign-in is not part of this change.

## What runs where

Local entrypoint (this repo):

```bash
python services/data-jobs/scripts/local_collect.py list
python services/data-jobs/scripts/local_collect.py run <name> --lake-dir /var/lib/invdash/lake
```

`list` prints job ids, America/New_York schedules, triggers, Parquet prefixes, and `API_KEY_*` names. The companion repo `ram290476/hybrid-cloud-dashboard` (branch `cursor/hybrid-cloud-v2-4a4d`) owns the cron, the Mac mini process supervisor, and wiring those env vars. Collectors must not bind port 8080. That port is Hybrido Tilt.

The handlers are the Lambda handlers. `LAKE_LOCAL_DIR` stores object keys as files, so partition paths and Parquet schemas match S3. A local run writes `curated/ingestion_runs/year=<YYYY>/month=<MM>/<run_id>.parquet`. That prefix is a new dataset: no Lambda handler passes `persist_runs`, so there is nothing historical to seed there. Local runs do not publish EventBridge `Job Finished` events. See the hard cutover gate above.

Tickers come from `WATCHLIST_TICKERS` (comma-separated, every valid symbol, plus the usual base tickers inside `watchlist_universe` / `collection_universe`) when `LOCAL_COLLECT=1`. If that variable is unset, the run scans the prefs table the same way Lambda does. Do not hard-code a ticker list in the companion.

Provider keys are `API_KEY_<NAME>` with hyphens turned into underscores (`alpaca-key-id` becomes `API_KEY_ALPACA_KEY_ID`). Local collect does not read SSM, so it does not call KMS for those keys. `SEC_USER_AGENT` is still required for the SEC jobs.

## Schedule cadence

Times are `America/New_York`, the same expressions as `var.jobs`.

| Collector | Job id | Schedule | Also triggered by |
| --- | --- | --- | --- |
| daily-prices | D4 | `cron(45 16 ? * MON-FRI *)` | |
| hourly-prices | H1 | `cron(5 10-16 ? * MON-FRI *)` | |
| news-sentiment | H2 | `cron(15 * ? * MON-FRI *)` | |
| regulatory-feeds | H3 | `cron(25 6-22 ? * MON-FRI *)` | |
| gov-contracts | D5 | `cron(45 17 ? * MON-FRI *)` | |
| macro-daily | D1 | `cron(0 7 ? * MON-FRI *)` | |
| q1-fundamentals | Q1 | `cron(30 8 ? * MON *)` | |
| q2-company-ir-extract | Q2X | none (event-only) | `job:Q2C?partial` |
| short-interest | SHORT | `cron(30 18 ? * MON-FRI *)` | |
| options-daily | OPTIONS | `cron(50 16 ? * MON-FRI *)` | |
| backfill | BACKFILL | `rate(15 minutes)` | |
| price-reconcile | RECONCILE | `cron(15 19 ? * MON-FRI *)` | |
| release-day | M1 | `cron(35 6 ? * MON-FRI *)` | `job:BACKFILL?batches>0`, `job:D4`, `job:RECONCILE` |
| sec-filings | SEC | `cron(0 6 ? * MON-FRI *)` | |
| fund-filings | FUND | `cron(0 7 ? * MON-FRI *)` | |
| trend-metrics | TREND | none (event-only) | `job:D4`, `job:M1`, `job:RECONCILE`, `job:D1`, `job:BACKFILL?batches>0` |

Run `trend-metrics` after a local daily-prices, macro-daily, release-day, price-reconcile, or backfill that stored rows. It computes metrics for the whole watchlist.

`q2-company-ir-extract` has no schedule. Q2C stays on AWS and the event rule that starts extract on Lambda stays enabled when the schedule flag is flipped. Do not also run extract on Hybrido until that rule is disabled, or both sides will write `curated/company_metrics/`.

`release-day` creates one-off Scheduler `at()` schedules only when `SCHEDULER_ROLE_ARN` is set. The local CLI does not set it.

## Environment

Set by the CLI:

| Variable | Value |
| --- | --- |
| `LOCAL_COLLECT` | `1` |
| `LAKE_LOCAL_DIR` | absolute lake directory, mode `0700`, and not the PelFi mirror directory |
| `LAKE_BUCKET` | lake bucket name. The CLI sets `invdash-lake` when this is empty so handlers that require it can run. Set the real bucket name before sync |
| `POWERTOOLS_TRACE_DISABLED` | `true` |
| `POWERTOOLS_SERVICE_NAME` | `invdash` |
| `POWERTOOLS_METRICS_NAMESPACE` | `InvestorDashboard` |
| `AWS_DEFAULT_REGION` | `us-west-1` if unset |
| `AWS_EC2_METADATA_DISABLED` | `true` if unset |

The companion also supplies `WATCHLIST_TICKERS` or prefs credentials, the `API_KEY_*` values for that job, `SEC_USER_AGENT` where the Lambda environment has it, `OPTIONS_ENABLED`, `MAX_USER_TICKERS`, and the `BACKFILL_*` knobs.

Keep the env file at mode `0600` and the lake directory at mode `0700`. LocalLake creates new files at `0600` and new directories at `0700`.

## Upward sync

```bash
LAKE_BUCKET=<lake-bucket> python services/data-jobs/scripts/sync_parquet_to_lake.py --lake-dir /var/lib/invdash/lake --dry-run
LAKE_BUCKET=<lake-bucket> python services/data-jobs/scripts/sync_parquet_to_lake.py --lake-dir /var/lib/invdash/lake
LAKE_BUCKET=<lake-bucket> python services/data-jobs/scripts/sync_parquet_to_lake.py --lake-dir /var/lib/invdash/lake --include-serving-json
```

`--lake-dir` must be a different directory from PelFi's downward mirror. When `HYBRIDO_MIRROR_DIR` is set to that mirror, the script refuses a lake directory that is the same path or nested with it.

Dry-run calls `aws s3api list-objects-v2` only and prints `create`, `update`, or `skip` plus a summary. It compares size and last-modified time, the same rule as `aws s3 sync`. It does not use ETags. It does not put objects. The Parquet upload is `aws s3 sync` per prefix with `--profile invdash-hybrido-parquet-write`, `--sse AES256`, `--content-type application/vnd.apache.parquet`, `--exclude *`, `--include *.parquet`. The script refuses `--delete`. A prefix with no local directory is skipped, so a collector that has not run yet does not fail the rest of the upload.

`--include-serving-json` is off by default. Turn it on at cutover, or the AWS dashboard inputs go stale. It uploads only:

- `serving/filings/<T>.json`
- `serving/fundamentals_quarterly.json`
- `serving/trend_metrics/latest/<T>.json`
- `curated/release_calendar/upcoming.json`

Each copy uses `--sse AES256` and `--content-type application/json`. `serving/dashboard.json` is never uploaded. `dashboard-build` still writes that object on AWS.

Allowlist (23 prefixes):

`curated/prices_daily`, `curated/prices_hourly`, `curated/news_articles`, `curated/news_daily`, `curated/filings`, `curated/events`, `curated/events_daily`, `curated/contracts`, `curated/contract_opportunities`, `curated/macro_daily/source=fred`, `curated/fundamentals_quarterly`, `curated/company_metrics`, `curated/short_interest`, `curated/options_daily`, `curated/releases`, `curated/macro_daily/source=releases`, `curated/sec_filings`, `curated/fund_holdings`, `curated/manager_holdings`, `curated/fund_filings`, `curated/fund_universe`, `serving/trend_metrics`, `curated/ingestion_runs`.

Ram approved the role `invdash-hybrido-parquet-write` and its inline policy on 2 Dec 2026. The role exists. This repo does not create it and does not change IAM. The IAM Roles Anywhere trust anchor, profile, and certificate are still pending Ram's creation, so the profile `invdash-hybrido-parquet-write` cannot assume the role yet.

The upload uses list and put. Dry-run reads size and `LastModified` from `list-objects-v2`, which is `s3:ListBucket`. It does not call `s3:GetObject`. Leave the approved inline policy as it is. If that policy includes `s3:GetObject`, it is not required for this upload; the seed download should use the read-only mirror principal instead. Do not add `s3:GetObject` if the approved policy does not already have it. Do not add `s3:DeleteObject` or `events:PutEvents`.

`curated/ingestion_runs` is new. Do not expect objects there before the first local run.

## Cutover order

Running the local writers and the AWS writers at the same time overwrites shared yearly partitions (`curated/prices_daily`, and any other key both sides upsert). Use this order:

1. Seed the local lake directory with a read-only download of the existing Parquet prefixes. No `--delete`. Use a read-only principal. The directory must not be PelFi's mirror directory.
2. Do not continue until the Job Finished gate above is met.
3. Disable the AWS Scheduler schedules for the migrated collectors (`disable_hybrido_collector_schedules = true`). That is an in-place update. Event rules stay.
4. Sync local Parquet up, with `--include-serving-json`.
5. Enable the local cron.

Until step 3, leave the local cron off so the two writers do not share a partition.

## Downward mirror

PelFi's IRA routine keeps a read-only sync from S3 to Hybrido for `curated/macro_daily/*`, `curated/release_calendar/*`, `curated/releases/*`, `serving/trend_metrics/*`, and `serving/dashboard.json`. Nothing in this change edits that sync. The upward script never uploads `serving/dashboard.json` and never deletes. With `--include-serving-json` it does upload `curated/release_calendar/upcoming.json` and `serving/trend_metrics/latest/<T>.json`, which the mirror reads. Keep `--lake-dir` off the mirror directory so the upward tree and the downward tree stay separate.

## Jobs that stay on AWS

| Job | Job id | Why it stays |
| --- | --- | --- |
| q2-company-ir-collect | Q2C | `raw/company_ir/` JSON and documents |
| q2-company-ir-serve | Q2S | `serving/stock/` |
| deep-dive-collect | DEEP | `curated/deep_dive/` JSON |
| fund-profile | FUNDPROFILE | fund profile JSON |
| dashboard-build | DASHBOARD | `serving/dashboard.json`, chart data, funds, managers |
| status-feed | (trigger `job:*`) | `serving/status.json` |

`prefs_api`, `sms_notifier`, and `key_rotation_check` are not collectors and stay on AWS.

`dashboard-build` publishes on its weekday schedule only when a Job Finished event left the dashboard pending. `status-feed` rebuilds on every `job:*` event. Local collectors do not emit `Job Finished`. That is the hard cutover gate at the top of this page. The parquet-write role is not an EventBridge principal.

## Schedule flag

`disable_hybrido_collector_schedules` defaults to **false**. True sets `state = DISABLED` on the Scheduler schedules for the migrated jobs that have a schedule. `for_each` is still `local.scheduled`, so Terraform updates the schedule in place. It does not destroy or replace the schedule, the Lambda, or the event rule. Event-only jobs (`trend-metrics`, `q2-company-ir-extract`) have no schedule resource. Job-chain rules that target migrated jobs keep running, including Q2C to extract and the rules that start `trend-metrics` and `release-day`. The `ticker-added` rules for `q1-fundamentals`, `short-interest`, `backfill`, `sec-filings`, and `fund-filings` are removed: a watchlist save does not start them, and the next scheduled run picks up a new ticker. `q2-company-ir-collect` and `deep-dive-collect` stay on AWS and still have `ticker-added` rules.

## Freshness check after cutover

Compare a local `curated/fundamentals_quarterly` and `curated/company_metrics` run with the SEC companyfacts snapshot the Deep Dive cycle matched on 1 Dec 2026 (the Nov 24 snapshot). The check list in #337 is AAPL, AMZN, BYND, EVGO, GOOG, META, MRVL, NVDA, PLTR, QS, SPCX, and TSLA. Collection itself follows the watchlist, not that list. Known gaps must still be present: NVIDIA ends at the Jul 26 quarter, Marvell ends at the Aug 1 quarter, diluted EPS is missing fiscal-year-end quarters, Amazon gross profit in companyfacts only goes through 2009, and QuantumScape has no revenue series. Those gaps are not regressions. This repo's tests check schema and partition parity, not a live EDGAR pull.
