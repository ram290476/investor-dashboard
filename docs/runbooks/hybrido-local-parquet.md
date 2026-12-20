# Hybrido local data jobs

Issues [#337](https://github.com/ram290476/investor-dashboard/issues/337) and [#347](https://github.com/ram290476/investor-dashboard/issues/347). All 22 data jobs in `var.jobs` can run on the Hybrido Mac mini and upload to the lake. AWS schedules, EventBridge rules, the deploy-time Lambda invoke, and release-day one-off schedules stay **enabled** until Ram sets a default-false flag. Do not `terraform apply` from a laptop. Do not delete log groups or lake objects. Log groups have `prevent_destroy` and 400-day retention.

`prefs_api`, `sms_notifier`, and `key_rotation_check` stay on AWS. `prefs_api` still publishes `TickerAdded`.

## Flags that must stay false until Ram says otherwise

Production reads these from the GitHub environment secret `TERRAFORM_TFVARS`. Changing that secret is an approval step. Merging the code leaves every default false, so a deploy does not disable a schedule or a rule.

| Flag | Default | What true does | What it does not do |
| --- | --- | --- | --- |
| `disable_hybrido_collector_schedules` | false | `DISABLED` on the 16 Parquet collector schedules, in place | Does not disable event rules, JSON jobs, or Lambdas |
| `disable_hybrido_json_job_schedules` | false | `DISABLED` on `q2-company-ir-collect`, `deep-dive-collect`, `fund-profile`, `dashboard-build` | `q2-company-ir-serve` and `status-feed` have no schedule |
| `disable_hybrido_job_event_rules` | false | `DISABLED` on every data-job EventBridge rule, in place | Does not delete the rule. `TickerAdded` from prefs_api then starts nothing on Lambda |
| `disable_hybrido_release_one_offs` | false | Sets `DISABLE_RELEASE_ONE_OFFS=1` so release-day stops creating `at()` schedules | Does not delete `invdash-m1-*` schedules that already exist. They delete themselves after they run |
| `enable_hybrido_lake_write` | false | Manages the upload role, an additive write policy, and the Roles Anywhere profile | Does not create a certificate or a trust anchor |

GitHub Actions variable `SKIP_HYBRIDO_DEPLOY_JOB_INVOKE` is not set by the workflow. Leave it unset. The deploy step still invokes company-IR collect, extract, deep-dive, and serve. Set the variable to the string `true` only after Hybrido owns those four jobs. Extract writes `curated/company_metrics/`.

## Writers that stay on AWS while the Parquet schedule flag is the only one on

`disable_hybrido_collector_schedules` does not stop these:

1. `TickerAdded` (`prefs_api.publish_ticker_added`) starts q2-company-ir-collect and deep-dive-collect. It does not start q1-fundamentals, short-interest, backfill, sec-filings, or fund-filings. Those five pick up a new watchlist ticker on their next schedule. Backfill's 15-minute run scans the watchlist for symbols with no checkpoint.
2. `job:Q2C?partial` starts q2-company-ir-extract.
3. `job:BACKFILL?batches>0`, `job:D4`, `job:RECONCILE`, `job:M1`, and `job:D1` start release-day and trend-metrics. `job:BACKFILL?tickers_completed>0` starts dashboard-build.
4. `.github/workflows/deploy.yml` invokes collect, extract, deep-dive, and serve on every production deploy.
5. `release_day.ensure_schedules` creates one-off `at()` schedules that are not in Terraform. `job:*` starts status-feed. Partial extract or deep-dive starts q2-company-ir-serve.

## Local chain instead of PutEvents

Local runs do not call `emit_job_finished`. The upload role does not get `events:PutEvents`. A second writer would start if Hybrido published Job Finished while the AWS rules were still enabled.

`local_collect.py run <job> --follow` applies the same trigger grammar as the EventBridge rules and then runs those handlers locally. `--own-events` is required before that chain runs `q2-company-ir-extract`. Without it, extract is skipped so `curated/company_metrics/` still has one writer.

```bash
python services/data-jobs/scripts/local_collect.py list
python services/data-jobs/scripts/local_collect.py run daily-prices --lake-dir /var/lib/invdash/lake
python services/data-jobs/scripts/local_collect.py run daily-prices --lake-dir /var/lib/invdash/lake --follow --own-events
python services/data-jobs/scripts/local_collect.py ticker-added --ticker SYMBOL --lake-dir /var/lib/invdash/lake --own-events
WATCHLIST_TICKERS=AAA,ZZZ python services/data-jobs/scripts/local_collect.py sync-tickers --lake-dir /var/lib/invdash/lake --own-events
python services/data-jobs/scripts/local_collect.py due --lake-dir /var/lib/invdash/lake --dry-run
```

`sync-tickers` reads `WATCHLIST_TICKERS` only. The first run records the list and starts nothing. Later runs start `ticker-added` for symbols that were not in the list. Do not hard-code tickers. The state file is `/var/lib/invdash/lake/.hybrido/seen-tickers.json` and is not uploaded.

`due` runs release-day for `at()` times in the last 30 minutes, from `curated/release_calendar/upcoming.json`. It does not delete AWS schedules. Pass `--follow --own-events` so a release that stored rows can start trend-metrics locally.

`LAKE_LOCAL_DIR` stores object keys as files. A local run writes `curated/ingestion_runs/`. Provider keys are `API_KEY_<NAME>` with hyphens turned into underscores. The Finnhub token must never be printed. `SEC_USER_AGENT` is still required for the SEC jobs.

## Schedules

Times are `America/New_York`, the same expressions as `var.jobs`.

| Job | Id | Schedule | Also triggered by |
| --- | --- | --- | --- |
| daily-prices | D4 | `cron(45 16 ? * MON-FRI *)` | |
| hourly-prices | H1 | `cron(5 10-16 ? * MON-FRI *)` | |
| news-sentiment | H2 | `cron(15 * ? * MON-FRI *)` | |
| regulatory-feeds | H3 | `cron(25 6-22 ? * MON-FRI *)` | |
| gov-contracts | D5 | `cron(45 17 ? * MON-FRI *)` | |
| macro-daily | D1 | `cron(0 7 ? * MON-FRI *)` | |
| q1-fundamentals | Q1 | `cron(30 8 ? * MON *)` | |
| q2-company-ir-collect | Q2C | `cron(15 7 ? * MON-FRI *)` | ticker-added, `job:H3` |
| q2-company-ir-extract | Q2X | none | `job:Q2C?partial` |
| q2-company-ir-serve | Q2S | none | `job:Q2X?partial`, `job:DEEP?partial` |
| deep-dive-collect | DEEP | `cron(0 8 ? * MON *)` | ticker-added |
| short-interest | SHORT | `cron(30 18 ? * MON-FRI *)` | |
| options-daily | OPTIONS | `cron(50 16 ? * MON-FRI *)` | |
| backfill | BACKFILL | `rate(15 minutes)` | |
| price-reconcile | RECONCILE | `cron(15 19 ? * MON-FRI *)` | |
| release-day | M1 | `cron(35 6 ? * MON-FRI *)` | `job:BACKFILL?batches>0`, `job:D4`, `job:RECONCILE` |
| sec-filings | SEC | `cron(0 6 ? * MON-FRI *)` | |
| fund-filings | FUND | `cron(0 7 ? * MON-FRI *)` | |
| fund-profile | FUNDPROFILE | `cron(0 8 ? * MON *)` | |
| trend-metrics | TREND | none | `job:D4`, `job:M1`, `job:RECONCILE`, `job:D1`, `job:BACKFILL?batches>0` |
| dashboard-build | DASHBOARD | weekdays 07:45 through 21:45 ET | job events listed in `var.jobs`; a schedule publishes only when pending |
| status-feed | STATUS | none | `job:*` |

## Upward sync

```bash
LAKE_BUCKET=<lake-bucket> python services/data-jobs/scripts/sync_parquet_to_lake.py --lake-dir /var/lib/invdash/lake --dry-run
LAKE_BUCKET=<lake-bucket> python services/data-jobs/scripts/sync_parquet_to_lake.py --lake-dir /var/lib/invdash/lake --include-serving-json --include-json-jobs
```

The default upload is still the 23 Parquet prefixes, SSE-S3 (`AES256`), no `--delete`. `--include-serving-json` uploads filings, fundamentals, trend latest, and `curated/release_calendar/upcoming.json`. It does not upload `serving/dashboard.json`.

`--include-json-jobs` uploads the JSON, raw, and serving objects the jobs write, including `serving/dashboard.json`, its gzip sibling, and `serving/status.json`. Lease files are skipped. The live role's inline policy does not allow those prefixes until Ram approves the IAM change. A sync of a prefix the role cannot put will fail closed and will not delete.

`--lake-dir` must not be the PelFi mirror directory (`HYBRIDO_MIRROR_DIR`).

## IAM

The role `invdash-hybrido-parquet-write` already exists. It was created outside Terraform. This repo does not change it while `enable_hybrido_lake_write` is false.

When Ram turns that flag on, Terraform adopts the role (import it first), pins the trust policy to `hybrido_trust_anchor_arn` and certificate CN `invdash-hybrido-parquet-sync`, and adds inline policy `hybrido-all-jobs-write`. That policy is `s3:PutObject` (AES256 required), `s3:AbortMultipartUpload`, and `s3:ListBucket` on the job prefixes. It denies `s3:DeleteObject` and `s3:GetObject`. It does not grant `events:PutEvents`. `prevent_destroy` is set on the role, the policy, and the profile.

The trust anchor and the certificate are still Ram's to create. The deploy role cannot `iam:PassRole` to `rolesanywhere.amazonaws.com`. An administrator has to add that service to `PassProjectRoles` before the profile can be created. That edit is an administrator apply because the deploy role cannot change its own policy.

The read-only user `invdash-mirror-ro` stays the principal for the downward mirror and for the seed download.

## Cutover

Do these in order. Stop if a plan would destroy or replace anything. A normal plan shows `0 to destroy`.

1. Seed the local lake from a read-only download. No `--delete`. The directory is not the PelFi mirror.
2. Run the local jobs **without** `--follow` and **without** `--own-events`, and do not sync serving JSON yet. AWS is still the publisher.
3. Administrator: create the Roles Anywhere trust anchor and certificate (CN `invdash-hybrido-parquet-sync`). Add `rolesanywhere.amazonaws.com` to `PassProjectRoles`. Attach the workload boundary if the existing role does not have it. Import the role. Set `enable_hybrido_lake_write` and `hybrido_trust_anchor_arn` in `TERRAFORM_TFVARS`.
4. Confirm a dry-run of `--include-json-jobs` is only creates and updates.
5. Put provider keys and `SEC_USER_AGENT` on the Mac (mode `0600`). Do not print the Finnhub token. Set `WATCHLIST_TICKERS` from the watchlist, not from a fixed list.
6. Set `SKIP_HYBRIDO_DEPLOY_JOB_INVOKE` to `true` so the next deploy does not invoke extract.
7. Set `disable_hybrido_release_one_offs`. Wait until existing `invdash-m1-*` schedules have run and removed themselves, or disable those schedules in the console. Do not delete them by hand if you can disable them.
8. Set `disable_hybrido_collector_schedules`, `disable_hybrido_json_job_schedules`, and `disable_hybrido_job_event_rules` together.
9. Turn on the local cron with `--follow --own-events`, `sync-tickers`, and `due --follow --own-events`. Sync with `--include-serving-json --include-json-jobs`.

Until step 8, leave `--own-events` off. Until step 9, leave the local cron off for any job AWS is still running.

## Rollback

Set the four disable flags back to false and clear `SKIP_HYBRIDO_DEPLOY_JOB_INVOKE`. Schedules and rules return to `ENABLED` in place. Lambdas and log groups are still there. Turn off the Hybrido cron, including `--own-events`, before the AWS writers start again. Leave `enable_hybrido_lake_write` as it is if the role should stay; `prevent_destroy` stops a flag flip from deleting it.
