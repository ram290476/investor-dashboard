# Investor Dashboard: observability, reliability and security baseline

Terraform configuration for the Investor Dashboard's AWS foundation and application services:
logging, monitoring, alerting, backup/security controls, private CloudFront site hosting,
Cognito sign-in, preferences/data API and container-image jobs. These controls are not a
FedRAMP authorization; see the scope note below.

See the [deployment and operations guide](../../docs/operations.md) for the UI, API, historical
backfill, scheduled refreshes, CI/CD setup, monitoring and troubleshooting.

Everything deploys to `us-west-1` by default (DR copy in `us-west-2`); the `us_east_1` module adds the few pieces AWS only offers in us-east-1. When `site_domain` is set, the site module also requests the CloudFront ACM certificate in us-east-1. It does not create DNS records.

Expected cost: **about $22-36 a month** in year 1 (see the cost table in the [architecture doc](../../docs/architecture-infrastructure.md#cost-estimate)). The AWS Budgets monthly cap is `monthly_budget_usd` (default **$15**), with email at 80% actual and 100% forecast. That cap is below the year-1 estimate, so a bill in the estimate range crosses it. Deploy production can override the default from the `TERRAFORM_TFVARS` secret; see the [operations guide](../../docs/operations.md). Use the
30-day GuardDuty and Security Hub trials and the 15-day Inspector trial to see your real numbers.

## What it deploys

| Module | What it creates | Main controls |
| --- | --- | --- |
| `kms` | Data key (multi-Region primary; the us-west-2 replica key is removed, refs #337) and a separate audit key, both rotated yearly | SC-12, SC-13, SC-28 |
| `data_lake` | Versioned lake bucket defaulting to SSE-S3 (`AES256`); cross-region replication removed (refs #337). The us-west-2 bucket remains, also `AES256`, holding copies already written. Job dead-letter queue; ECR repo with immutable tags | CP-9, CP-10, SC-8, SC-28, SI-11 |
| `audit_logging` | Multi-Region CloudTrail (management + write-only lake data events + Lambda invokes, integrity validation; Insights off); Object-Locked audit bucket for CloudTrail (Standard 90 days, then Glacier); AWS Config continuous recording into a separate versioned config bucket (Config cannot write to Object Lock default-retention buckets); both kept 30 months with delete-deny policies | AU-2, AU-3, AU-6, AU-9, AU-11, AU-12, CM-2, CM-8 |
| `security_services` | GuardDuty detector suspended in place (`enable_guardduty` default false, #354; paid features stay disabled: S3 data events, Lambda network logs, EBS malware, RDS login events, EKS audit logs; S3 malware plan removed); Security Hub without the NIST 800-53 Rev 5 standard; Inspector for ECR only; Access Analyzer; account public-access block; EBS default encryption; IAM password policy | CA-7, RA-5, SI-2, SI-4, AC-3, AC-6, CM-6, IA-5 |
| `alerting` | Encrypted ops and security SNS topics; a notifier Lambda that caps email and optional SMS independently per issue per Pacific clock hour, then republishes to the ops and security delivery topics (`invdash-ops-alerts`, `invdash-security-alerts`, where the inboxes subscribe) and (when set) the SMS topic. Alarms and rules publish to the intake topics `invdash-ops-alarms` and `invdash-security-alarms`; 9 EventBridge rules (GuardDuty, Security Hub, Inspector, audit tampering, S3 exposure, IAM changes, risky sign-in, AWS Health, API key changes) | IR-4, IR-5, IR-6, AU-5, SI-4(5), AC-2(4) |
| `us_east_1` | What AWS only offers in us-east-1: the CloudFront 5xx alarm with its own KMS-encrypted topic, which invokes the primary-region notifier (ops email cap; no direct inbox subscription), and rules that forward IAM-change and root/global sign-in events to the primary region's bus, where `alerting` sends them to the security topic. Each event reaches one region's bus, so alerts are not doubled | SI-4, IR-6, AC-2(4), IA-2(1) |
| `observability` | KMS-encrypted log groups (400-day retention); saved Logs Insights queries; alarms incl. SLO burn rates; ops and SLO dashboards; optional external Synthetics canary; monthly budget | AU-4, AU-6, SI-4, CP-2, SA-9 |
| `api_keys` | 12 provider credentials as SSM SecureStrings (data key), each tagged with its rotation period; daily check (8:00 PT) that emails reminders 14, 7, 3, 1 and 0 days before a key is due, daily when overdue | IA-5, IA-5(h), SC-28 |
| `site_auth` | Invite-only Cognito user pool (Plus tier, MFA off / password-only for now, 15-char passwords), public PKCE web client with 1-hour tokens, 12-hour refresh and a 15-minute sign-in session, hosted sign-in domain | IA-2(1), IA-2(2), IA-5, AC-7, AC-12 |
| `site` | Private, versioned S3 static-site bucket; CloudFront Origin Access Control, HTTPS, SPA routing and security headers. Optional `site_domain`: us-east-1 ACM certificate (DNS validation CNAME is an output), CloudFront alias and TLS 1.2. No Route 53 records. `redirect_cloudfront_to_custom_domain` stays false (issue #103) | SC-8, SC-28 |
| `user_prefs` | DynamoDB `user_prefs` table (provisioned 5/5, auto scaling capped at 25 RCU and 25 WCU); site API `GET/PUT /prefs`, authenticated `GET /dashboard`, `/status`, and watchlist-scoped `/chart/{ticker}`, `/fund/{ticker}` and `/stock/{ticker}`, and admin-only `POST /admin/fund-flag/{ticker}/reset` (deletes only `curated/fund_universe/is_fund/<T>.json`); Cognito JWT authorizer; per-user isolation via session-tagged role and `dynamodb:LeadingKeys`; chart S3 reads scoped to `serving/chart_data/`, `serving/stock/` and `serving/funds/`; 5xx alarm | AC-3, AC-6, SC-28, CP-9 |
| `jobs` | Container-image job Lambdas with per-job roles, schedules and event triggers: daily prices, split/dividend reconcile, trends, fundamentals, short interest, options, five-year backfill, dashboard build and status feed; failures go to the dead-letter queue. Created once `jobs_image_uri` is set. `disable_hybrido_collector_schedules`, `disable_hybrido_json_job_schedules`, `disable_hybrido_job_event_rules`, and `disable_hybrido_release_one_offs` default to false. True disables schedules or rules in place, or stops new release-day `at()` schedules. It does not delete Lambdas, log groups, or schedules. See [the Hybrido runbook](../../docs/runbooks/hybrido-local-parquet.md) | AC-6, SI-11, CP-10 |
| `workload_boundary` | `invdash-workload-boundary` permissions boundary set on every IAM role in the stack: no IAM writes, no role assumption except the prefs API hop, explicit denies on the deploy role, OIDC provider, the boundary itself, IAM users/keys and boundary changes | AC-6, AC-6(10) |
| `github_deploy` | GitHub Actions OIDC provider (`token.actions.githubusercontent.com`, audience `sts.amazonaws.com`) and the `invdash-terraform-deploy` role, trusted only for this repository's `production` environment on `refs/heads/main` from `deploy.yml`: PowerUserAccess plus IAM limited to `invdash-*` roles carrying the boundary, a PassRole service allowlist, `iam:PassRole` on the Config service-linked role only to `config.amazonaws.com`, and denies on changing itself, the provider or boundary, assuming roles and Identity Center. The role has no permissions boundary. Set `github_oidc_provider_arn` to reuse an existing provider | AC-2, AC-3, AC-6, IA-2, IA-5 |
| `services/data-jobs/src/app/observability.py` | Powertools helper: JSON logs with `run_id`/`source_id`, X-Ray subsegments and custom metrics. A public `health.json` publisher is not yet wired. | AU-3, AU-8, SI-4 |
| `services/data-jobs/src/app/api_keys.py` | Reads keys with a 5-minute cache, so rotations apply without a redeploy | IA-5 |
| `infra/terraform/scripts/rotate-key.sh` | Stores a regenerated key without it touching shell history or the process list | IA-5(h) |
| `services/data-jobs/src/app/http_client.py` | httpx client that refuses any host outside the provider allowlist (compensating control for SC-7(5)) | SC-7, AC-4 |
| `services/data-jobs/src/app/universe.py` | Ticker union from all users (capped at `max_user_tickers`), index ETF proxies, Alpha Vantage sentiment rotation | |
| `services/data-jobs/src/app/status_feed.py` | Builds `serving/status.json` (job, status, last/next run) with S3 conditional writes | SI-4 |
| `services/data-jobs/src/app/collectors/` | Alpaca bars and options, FINRA short interest, Kalshi odds, Atlanta/Cleveland Fed, Yahoo backfill (parsers tested with fixtures) | |
| `services/data-jobs/src/functions/` | Handlers for collectors, price backfill, dashboard snapshot, authenticated API, status feed and key rotation | |
| `infra/docker/Dockerfile`, `services/data-jobs/requirements-jobs.txt` | One arm64 job image; each function picks its handler | CM-2 |
| `services/data-jobs/tests/` | Pytest coverage for trend math, fundamentals, API, collectors, retries, status, backfill and dashboard snapshot | SA-11 |
| `services/data-jobs/scripts/add_fundamental.py` | Adds a reviewed deliveries / FSD-subscriber row to the manual fundamentals file | SI-10 |
| `infra/terraform/canary/index.js` | Checks `health.json` through CloudFront for HTTP 200, data age and stale P1 sources | SI-4, CP-2 |
| `.github/workflows/ci.yml`, `deploy.yml` | CI validation and protected production deployment via GitHub OIDC; requires repository/environment setup described in [the operations guide](../../docs/operations.md) | CM-3, RA-5, SA-11, IA-5 |

## Before you apply

1. **Use a Paid-plan AWS account.** Free-plan accounts close after 6 months.
2. **Sign in through IAM Identity Center with MFA** (IA-2(1), IA-2(2)); avoid IAM users. The audit
   bucket policy only lets an Identity Center `AdministratorAccess` role or a role named
   `<project>-terraform-deploy` delete audit objects or change its lifecycle. Deploy as one of those.
3. **Check for existing services.** One Config recorder, one GuardDuty detector and one Security Hub
   account are allowed per region. If any already exist, `terraform import` them first.
4. **Format and validate.** This code was written without access to the Terraform binary; it was
   parsed with an HCL parser and cross-checked, but run these before your first commit:

   ```sh
   terraform fmt -recursive
   terraform init -backend=false && terraform validate
   ```

## Apply

```sh
cp terraform.tfvars.example terraform.tfvars   # set alert_emails
cp backend.tf.example backend.tf               # optional: remote state in S3
terraform init
terraform plan -out tfplan
terraform apply tfplan
```

Then confirm the SNS subscription emails on the `invdash-ops-alerts` and `invdash-security-alerts` delivery topics (one confirmation per topic per address). Stacks that already confirmed these before the notifier was added keep their subscriptions; nothing needs re-confirming.

`invdash-alert-notifier` subscribes to the `invdash-ops-alarms` and `invdash-security-alarms` intake topics and the CloudFront alarm topic (the last only when `alert_notifier_enabled`, a plan-time flag, is true; the Lambda ARN is unknown until apply and must not drive `count`). It sends at most `email_max_per_window` emails per issue per fixed Pacific clock window (default `email_window_minutes` 60, so 14:00-14:59 Pacific is one window and 15:00 starts the next). Windows are aligned to local midnight, not measured from the first message. SMS stays off until `alert_sms_e164` is set, then uses the same kind of window with its own `sms_window_minutes` and `sms_max_per_window` (defaults 60 and 1). The two channels do not share a counter. Repeats inside a window are logged with the issue key, the channel, and the suppressed count, and the next window's first message on that channel includes the count. The dedupe item expires at the end of the following window. A dedupe-store error still sends that channel. Confirm the handset subscription when SMS is on. Do not subscribe the inbox or the phone directly to the intake or CloudFront topics. AWS Budgets mail is not part of this cap. Vulnerability findings are keyed by CVE (or GHSA) id plus the affected ECR repository or Lambda function, not by the reporting product, so an Inspector finding and its Security Hub copy are one issue and mail once. Those keys use `vuln_window_minutes` (default 1440, one Pacific calendar day aligned to midnight) on both channels, so rescans and new image pushes with the same CVE do not re-send it every hour. Other security findings (GuardDuty, Security Hub controls, Inspector network findings) keep their product-specific keys and the normal windows.

## Application deployment and monitoring

The jobs module sets Lambda environments, X-Ray tracing, per-job IAM, retry/DLQ behavior and
configured schedules. The site/API/Cognito modules are part of the same Terraform root. Follow
the [Operations guide](../../docs/operations.md) to configure the protected GitHub deployment environment,
publish the UI and run the initial history load.

The CloudFront distribution is created with HTTPS redirection and security headers; CloudFront
5xx monitoring is connected to the distribution by default. The Synthetics data-freshness canary
is conditional on `health_url` and remains disabled until a non-sensitive public health document
is actually published. Do not expose `dashboard.json`, preferences, tokens or other user data to
make that check pass.

## API key rotation

| Key | Rotate every | Why |
| --- | --- | --- |
| `sam-gov` | 90 days | SAM.gov personal keys expire every 90 days |
| `alpaca-key-id`, `alpaca-secret-key` | 180 days | Account-level keys; use paper-trading keys only |
| `bls` | 365 days | BLS requires renewal at least once a year |
| `fred`, `finnhub`, `alpha-vantage`, `massive`, `bea`, `census`, `api-data-gov`, `acled-password`, `finra-client-id`, `finra-client-secret` | 365 days | Policy (keys never expire on their own) |

Change any period in `var.api_keys`. To rotate a key:

1. Regenerate it in the provider's dashboard (the reminder email has the link). If the provider allows two
   keys at once, create the new one first.
2. Run `scripts/rotate-key.sh <key>` and paste the value.
3. After the next job run succeeds, revoke the old key at the provider.
4. Rotate immediately, outside the schedule, if a key may have leaked.

Evidence for an assessor: the daily `key_rotation_status` log lines (kept 400 days), the CloudTrail
`PutParameter` events (30 months), and the `api-key-changed` security alert on every change.

## Users, preferences and data contracts (for the dashboard UI)

| Contract | Location | Fields |
| --- | --- | --- |
| Preferences API | `GET/PUT {site_api_endpoint}/prefs`, `Authorization: Bearer <Cognito access token>` | `tickers` (ordered, max 25; legacy over-limit lists may shrink/reorder but cannot add new symbols), `pinned` (max 6, subset of tickers), `display.time_zone` (IANA), `display.updown_palette` (`green-red`, `red-green`, `blue-orange`), `display.chart_period` (`1D`, `1W`, `1M`, `3M`, `YTD`, `1Y`, `3Y`, `5Y`; unknown values stored as `1M`), per-ticker `chart_settings` (max 5 allowlisted overlays and four lanes), `version` (send back on PUT; 409 if stale), `updated_at` |
| Chart series API | `GET {site_api_endpoint}/chart/{ticker}`, `Authorization: Bearer <Cognito access token>` | Daily histories from `serving/chart_data/<ticker>.json`, including the five-year price series. Allowed for a watchlist ticker or an index proxy (SPY, DIA, QQQ, IWM, XLY, ITA, SMH). Other symbols return 403 |
| Company page API | `GET {site_api_endpoint}/stock/{ticker}`, `Authorization: Bearer <Cognito access token>` | Approved metrics from `serving/stock/<ticker>.json`. A missing object is an empty page. Proposed metrics are removed. Tickers outside the watchlist return 403 |
| Daily prices | `curated/prices_daily/ticker=<T>/year=<YYYY>/prices.parquet`; recent tail on `serving/dashboard.json` `tickers.<T>.price_history`; full series on `serving/chart_data/<T>.json` | `date, close` (split-adjusted). `close_raw` (traded) and `adj_close` (split + dividend adjusted) are omitted when they equal `close`. `volume`, `volume_source` (`DS-05` Yahoo consolidated or `DS-02` Alpaca IEX), `volume_iex` (omitted when it equals `volume`). `volume_source_changes` lists each served date where the volume source changes. The dashboard tail is the last 64 sessions. The chart document keeps up to 1,260 sessions |
| Trend metrics | `serving/trend_metrics/ticker=<T>/trend_metrics.parquet`, `serving/trend_metrics/latest/<T>.json` | `series_id, ticker, date, value, chg_1w, chg_1m, chg_3m, z_1w, z_1m, z_3m, range_pct_1y, trend_state, days_in_state, corr_30d, corr_90d, effect, net_pressure` |
| Fundamentals | `serving/fundamentals_quarterly.json` | `ticker, metric (shares_outstanding, public_float_usd, gross_margin_gaap, revenue_gaap, gross_profit_gaap, deliveries, fsd_subscribers), fiscal_quarter, release_date, measurement_date, value, unit, source_id`; ticker_status distinguishes non-filers/no XBRL/no supported facts. Public float is reported USD, not float shares; the SI lane retains its existing estimation logic |
| Chart series | `serving/chart_data/<ticker>.json` | Five-year price history, macro series and pressure, correlation history, FINRA short interest (with SEC shares-outstanding proxy), options put/call and optional IV30, quarterly fundamentals |
| SEC filings | `curated/sec_filings/ticker=<T>/filings.parquet`; recent rows on `serving/filings/<T>.json`; a short copy on `serving/dashboard.json` `tickers.<T>.filings` | Accession, form, 8-K items, filed and accepted dates, period of report, fiscal period, primary document URL, exhibits, XBRL flag. Tickers without a CIK are `filings_status=no_sec_filer`. The five-year set stays off `dashboard.json`. |
| Refresh status | `serving/status.json` | `generated_at`, `jobs[]: job, name, status (ok, partial, failed, never_run), last_run, last_outcome, failed_sources, next_run, trigger`. SEC filings adds `summary` (tickers processed, new filings, failures, no_sec_filer) for the Data refresh pop-up. |

Sign-in is invite-only. Create the user in `us-west-1` and mark the email verified so
Forgot password can send a recovery code. An AWS CLI profile often defaults to `us-east-1`,
which is not this pool. Cognito MFA is off (password-only sign-in). To repair an existing
unverified user, see [Fix an existing user](../../docs/operations.md#fix-an-existing-user).

```sh
aws cognito-idp admin-create-user \
  --region us-west-1 \
  --user-pool-id <user-pool-id> \
  --username <email> \
  --user-attributes Name=email,Value=<email> Name=email_verified,Value=true \
  --desired-delivery-mediums EMAIL
```

## Accepted risk: job Lambdas run outside a VPC

Outside a VPC the functions can reach any internet host, which falls short of SC-7(5)
(deny outbound by default) and AC-4. Compensating controls that are still on: least-privilege job roles,
Inspector enhanced scanning of the container image in ECR, a host allowlist in the HTTP client, and only
public market data at stake. The GuardDuty detector is suspended (`enable_guardduty` default false, #354),
so its CloudTrail, DNS, and VPC flow analysis is off, and Lambda network logs stay disabled (accepted
cost-reduction risk below). Inspector Lambda scanning is off for the same reason. To close the gap, run
the jobs in a VPC with a NAT gateway and a Route 53 DNS Firewall allowlist (~$33/month) or AWS Network
Firewall (~$290/month).

## Accepted risk: December 2026 cost cuts (refs #337)

Approved by Ram Vallamsetti in December 2026 as a cost reduction (refs #337). These are off on purpose:

- **Security Hub NIST SP 800-53 Rev 5** is off. Security Hub itself stays on and can still aggregate GuardDuty and Inspector findings.
- **Inspector Lambda scanning** is off. Inspector scans ECR only.
- **GuardDuty paid features and the malware plan** are off. Lambda network logs, EBS malware protection, RDS login events, and EKS audit logs are pinned disabled. S3 data-event protection stays disabled. The S3 malware protection plan is removed (`removed`, `destroy = false`). The plan's IAM role remains; `enable_malware_protection` now only keeps that role.
- **The GuardDuty detector is suspended** (#354). `enable_guardduty` defaults to false, which sets `aws_guardduty_detector.this.enable` in place. The detector id, its disabled features, existing findings, and the `guardduty-findings` EventBridge rule stay. Setting the variable to true is an in-place update. Removing the resource or giving it `count` would destroy the detector.
- **Lake encryption and replication.** The data lake and the us-west-2 bucket default to SSE-S3 (`AES256`), and cross-region replication is removed. This reverses the [#330](https://github.com/ram290476/investor-dashboard/issues/330) keep-list item that kept customer-managed KMS encryption at rest (SC-28) on the lake. Objects written before 2026-12-01 stay SSE-KMS under the primary data key. The us-west-2 replica of that key is pending deletion (deletes 2026-12-08). The audit key and the us-east-1 alerts key stay.

A us-west-1 outage is not a failover onto a live replica. Restore versioned objects in us-west-1 when the region returns. The us-west-2 bucket is a stale copy under `AES256`: nothing new is replicated. Copies written before the cut were encrypted with the replica key. Reading those needs that key restored before 2026-12-08 (`aws kms cancel-key-deletion` in us-west-2), or the primary multi-Region data key replicated back to us-west-2 afterward.

## Security checks

The CI workflow runs Checkov against Terraform, Dockerfiles and GitHub Actions. Review its
findings for the current branch; an earlier scan result is not evidence that later changes pass.
Accepted-risk comments in infrastructure code explain individual Checkov suppressions.

## Cost levers

| Lever | Saves | Trade-off |
| --- | --- | --- |
| Config `recording_frequency = "CONTINUOUS"` (issue #349; the Dec 1 daily setting is reverted) | At the chart's midpoint of 1,500 configuration changes a month: about $13.50 if each change is on its own day, or about $4.50 if changes come in pairs. Across 1,000–2,000 changes and one or two changes per resource per day, about $3–$18. A periodic item is $0.012 and a continuous item is $0.003. Savings are $0 when the same resource changes 4 or more times in one day | None on scope. History is available as changes happen. `all_supported` and global IAM types stay on |
| `canary_rate_minutes = 60` (the default since #337) | ~$2.50/month versus a 15-minute canary | Outages detected in up to 2 h instead of 30 min |
| GuardDuty detector suspended (`enable_guardduty = false`, #354) | Foundational CloudTrail, DNS, and VPC flow analysis while the detector is suspended | The detector resource stays. Findings already stored stay. The `guardduty-findings` rule stays and receives nothing new until the detector is resumed. `enable_guardduty = true` is an in-place update |
| GuardDuty paid features and the S3 malware plan off (accepted, refs #337) | The add-ons. Malware Protection list price, if the plan were recreated, is $0.09/GB plus $0.215 per 1,000 objects after 1 GB and 1,000 objects free, not a flat monthly dollar | No scan of `raw/company_ir/` or `raw/fund_filings/`. `enable_malware_protection = false` drops the leftover IAM role (a destroy). The plan itself is already removed |
| Inspector `resource_types = ["ECR"]` (accepted, refs #337) | ~$0.30 per zip function | Lambda functions are not scanned. Only the container image is scanned |
| Security Hub NIST SP 800-53 Rev 5 off (accepted, refs #337) | The NIST standard's checks | No NIST control results. Security Hub stays on without that standard |
| Lake SSE-S3 (`AES256`) and no cross-region replication (accepted, refs #337; reverses the #330 CMK keep-list for the lake) | KMS requests on new lake objects, and the replica key. A cost review measured about **$4/month**, not the ~$50 premise in #337 | New lake and DR-bucket objects use SSE-S3. Objects written before 2026-12-01 stay SSE-KMS. Nothing new is copied to us-west-2 |
| `disable_hybrido_collector_schedules`, `disable_hybrido_json_job_schedules`, and `disable_hybrido_job_event_rules` (each default **false**, refs #337 and #347) | Lambda invocations after Hybrido is collecting and the local `--follow` chain is on | In-place `DISABLED` on schedules or event rules. Lambdas, log groups, and the rule resources stay. Release-day one-offs already created are not deleted |

## Scope

This aligns technical controls only. A FedRAMP authorization also needs a System Security Plan,
policies and procedures, a 3PAO assessment, POA&M tracking and monthly continuous-monitoring
reports. Those are out of scope for a personal system.
