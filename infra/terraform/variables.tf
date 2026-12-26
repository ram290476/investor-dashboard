variable "project" {
  description = "Short name used as a prefix for every resource. Lowercase letters, digits and hyphens."
  type        = string
  default     = "invdash"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,12}$", var.project))
    error_message = "project must be 3-13 lowercase letters, digits or hyphens, starting with a letter."
  }
}

variable "region" {
  description = "Primary AWS region. CloudFront metrics and global-service events (IAM, root sign-in) always land in us-east-1; the us_east_1 module covers those."
  type        = string
  default     = "us-west-1"
}

variable "cognito_login_branding_version" {
  description = "Cognito branding version: 1 keeps classic login with matching CSS; 2 enables Managed Login after the preflight/import steps in docs/operations.md."
  type        = number
  default     = 1

  validation {
    condition     = contains([1, 2], var.cognito_login_branding_version)
    error_message = "cognito_login_branding_version must be 1 or 2."
  }
}

variable "cognito_allow_branding_migration" {
  description = "Allow the deployment preflight to change an existing Cognito domain's branding version only after reviewing the migration and rollback procedure."
  type        = bool
  default     = false
}

variable "dr_region" {
  description = "Region for the replicated data lake copy (contingency planning). Must differ from region."
  type        = string
  default     = "us-west-2"

  validation {
    condition     = var.dr_region != var.region
    error_message = "dr_region must be a different region from region."
  }
}

variable "use_fips_endpoint" {
  description = "Send Terraform API calls to FIPS endpoints (SC-13). See providers.tf before enabling."
  type        = bool
  default     = false
}

variable "alert_emails" {
  description = "Inboxes for ops alerts, including the CloudFront alarm. The notifier republishes to the ops delivery topic (<name>-ops-alerts); each address must confirm that subscription once. Do not also subscribe these addresses to the intake topics (<name>-ops-alarms, <name>-security-alarms) or the CloudFront alarm topic."
  type        = list(string)
}

variable "security_alert_emails" {
  description = "Optional separate recipients for security alerts, on the security delivery topic (<name>-security-alerts). Defaults to alert_emails when empty. Each address must confirm that subscription."
  type        = list(string)
  default     = []
}

variable "alert_notifier_enabled" {
  description = "Subscribe the us-east-1 CloudFront alarm topic to the alert notifier Lambda (which caps and sends email and SMS). Plan-time switch: the notifier ARN is unknown until apply on first create, so it cannot drive count (deploy #199). False leaves the CloudFront 5xx alarm without email or SMS."
  type        = bool
  default     = true
}

variable "email_window_minutes" {
  description = "Email cap window in minutes. Windows are fixed America/Los_Angeles clock buckets aligned to local midnight, not a rolling interval from the first email. 60 is one clock hour (14:00-14:59 Pacific). Independent of sms_window_minutes."
  type        = number
  default     = 60

  validation {
    condition     = var.email_window_minutes >= 1 && var.email_window_minutes <= 1440
    error_message = "email_window_minutes must be from 1 to 1440."
  }
}

variable "email_max_per_window" {
  description = "Maximum emails for one issue (CloudWatch alarm name, or job and error code) per email clock window. Further repeats are logged and not mailed. Independent of sms_max_per_window."
  type        = number
  default     = 1

  validation {
    condition     = var.email_max_per_window >= 1 && var.email_max_per_window <= 100
    error_message = "email_max_per_window must be from 1 to 100."
  }
}

variable "vuln_window_minutes" {
  description = "Cap window in minutes for vulnerability findings (CVE or GHSA id). The notifier keys these by id and affected resource (ECR repository or Lambda function), not by Inspector vs Security Hub, so both reports of one CVE are one issue. This window replaces email_window_minutes and sms_window_minutes for those keys, so rescans and new image pushes do not re-send the same CVE each hour. Fixed America/Los_Angeles clock buckets aligned to local midnight; 1440 (default) is one Pacific calendar day. Other findings keep the normal windows."
  type        = number
  default     = 1440

  validation {
    condition     = var.vuln_window_minutes >= 1 && var.vuln_window_minutes <= 1440
    error_message = "vuln_window_minutes must be from 1 to 1440."
  }
}

variable "alert_sms_e164" {
  description = "E.164 mobile number for SMS alerts, for example +14155552671. Empty leaves SMS off. Email still goes through the notifier and stays capped. Do not subscribe this number, or an inbox, directly to the ops, security, or CloudFront topics; that bypasses the cap."
  type        = string
  default     = ""

  validation {
    condition     = var.alert_sms_e164 == "" || can(regex("^\\+[1-9][0-9]{7,14}$", var.alert_sms_e164))
    error_message = "alert_sms_e164 must be empty or an E.164 number such as +14155552671."
  }
}

variable "sms_window_minutes" {
  description = "SMS cap window in minutes. Windows are fixed America/Los_Angeles clock buckets aligned to local midnight, not a rolling interval from the first text. 60 is one clock hour (14:00-14:59 Pacific). Independent of email_window_minutes."
  type        = number
  default     = 60

  validation {
    condition     = var.sms_window_minutes >= 1 && var.sms_window_minutes <= 1440
    error_message = "sms_window_minutes must be from 1 to 1440."
  }
}

variable "sms_max_per_window" {
  description = "Maximum SMS messages for one issue (CloudWatch alarm name, or job and error code) per SMS clock window. Further repeats are logged and not texted. Independent of email_max_per_window."
  type        = number
  default     = 1

  validation {
    condition     = var.sms_max_per_window >= 1 && var.sms_max_per_window <= 100
    error_message = "sms_max_per_window must be from 1 to 100."
  }
}

variable "monthly_budget_usd" {
  description = "Monthly cost budget in USD (default 15). Emails at 80% actual and 100% forecast. A monthly_budget_usd line in the Deploy production TERRAFORM_TFVARS secret overrides this default."
  type        = number
  default     = 15
}

variable "audit_retention_days" {
  description = "Days to keep audit records (AU-11). Default 913. CloudTrail objects stay in Standard for 90 days, then Glacier until this expiration. Retention length meets OMB M-21-31 and its 2026 successor M-26-14."
  type        = number
  default     = 913
}

variable "audit_object_lock_mode" {
  description = "S3 Object Lock mode for the audit bucket (AU-9). GOVERNANCE lets a privileged admin remove locks; COMPLIANCE cannot be undone by anyone, including root."
  type        = string
  default     = "GOVERNANCE"

  validation {
    condition     = contains(["GOVERNANCE", "COMPLIANCE"], var.audit_object_lock_mode)
    error_message = "audit_object_lock_mode must be GOVERNANCE or COMPLIANCE."
  }
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention for application logs. 400 days keeps 12+ months searchable."
  type        = number
  default     = 400
}

variable "function_names" {
  description = "Lambda function names the app will deploy. Log groups are pre-created with KMS encryption and retention."
  type        = list(string)
  default = [
    "invdash-h1-prices", "invdash-h2-news", "invdash-h3-regulatory",
    "invdash-d1-macro", "invdash-d2-sweep", "invdash-d3-rates", "invdash-d4-close", "invdash-d5-contracts",
    "invdash-w1-weekly", "invdash-m1-release", "invdash-c1-calendar", "invdash-a1-annual",
    "invdash-build-serving", "invdash-build-analytics", "invdash-compaction",
  ]
}

variable "max_tickers_per_user" {
  description = "Per-user watchlist limit, mirrored by the frontend. Legacy lists may shrink but not grow."
  type        = number
  default     = 25
  validation {
    condition     = var.max_tickers_per_user == 25
    error_message = "The frontend watchlist limit is 25; update both surfaces before changing this limit."
  }
}

variable "metrics_namespace" {
  description = "CloudWatch namespace for custom metrics. Job metrics use one service dimension. DashboardRawBytes and DashboardGzipBytes feed the 4 MiB payload alarm, ahead of the 6 MiB Lambda response limit."
  type        = string
  default     = "InvestorDashboard"
}

variable "health_url" {
  description = "Public HTTPS URL of the non-sensitive freshness health document consumed by the canary. Leave empty until a publisher and public endpoint are configured."
  type        = string
  default     = ""
}

variable "canary_runtime" {
  description = "CloudWatch Synthetics runtime. syn-nodejs-puppeteer-17.0 is the newest as of Oct 2026."
  type        = string
  default     = "syn-nodejs-puppeteer-17.0"
}

variable "canary_rate_minutes" {
  description = "How often the external health canary runs. Hourly (issue #337) costs well under $1/month; 15 min cost about $3.40/month."
  type        = number
  default     = 60
}

variable "cloudfront_distribution_id" {
  description = "Override the CloudFront distribution watched by the 5xx alarm. Leave empty to use the distribution this stack creates."
  type        = string
  default     = ""
}

variable "enable_cloudfront_alarms" {
  description = "Create the CloudFront 5xx alarm (and its us-east-1 topic and key). A static flag, so the first plan works before the distribution exists."
  type        = bool
  default     = true
}

variable "enable_guardduty" {
  description = "Run the us-west-1 GuardDuty detector when true. False (the default) suspends detector 6cb5e1de32374fe1a4366656cb5fe562 in place, matching the manual suspend at 12:16 PM PT on Dec 13 2026 (issue #354). The detector resource, its disabled features, and the guardduty-findings EventBridge rule stay. Setting true is an in-place update. Do not remove the resource: deleting a detector drops its findings."
  type        = bool
  default     = false
}

variable "enable_malware_protection" {
  description = "Keep the GuardDuty Malware Protection plan for downloaded documents under raw/company_ir/ and raw/fund_filings/ (SI-3). List price is $0.09 per GB scanned plus $0.215 per 1,000 objects evaluated, after 1 GB and 1,000 objects free per month per Region. Since issue #337 (2026-12-01) the plan itself is removed; this flag now only keeps the plan's IAM role and policy. Setting it false destroys that role, which is a destroy; leave it true."
  type        = bool
  default     = true
}

variable "api_keys" {
  description = "Provider credentials kept in SSM, with how often each must be rotated (IA-5). Sources are catalog IDs."
  type = map(object({
    provider       = string
    sources        = list(string)
    rotation_days  = number
    regenerate_url = string
  }))
  default = {
    # Provider-enforced: SAM.gov personal keys expire every 90 days.
    sam-gov = { provider = "SAM.gov", sources = ["DS-68", "DS-69"], rotation_days = 90, regenerate_url = "https://sam.gov/profile/details" }
    # Account-level keys: use paper-trading keys only (they can place paper orders); 180 days.
    alpaca-key-id     = { provider = "Alpaca", sources = ["DS-02", "DS-82"], rotation_days = 180, regenerate_url = "https://app.alpaca.markets/" }
    alpaca-secret-key = { provider = "Alpaca", sources = ["DS-02", "DS-82"], rotation_days = 180, regenerate_url = "https://app.alpaca.markets/" }
    # Provider-enforced: BLS registration must be renewed at least once a year.
    bls = { provider = "BLS", sources = ["DS-21"], rotation_days = 365, regenerate_url = "https://data.bls.gov/registrationEngine/" }
    # Policy: yearly rotation for keys that never expire.
    fred           = { provider = "FRED", sources = ["DS-15", "DS-16", "DS-26", "DS-39", "DS-45", "DS-23"], rotation_days = 365, regenerate_url = "https://fredaccount.stlouisfed.org/apikeys" }
    finnhub        = { provider = "Finnhub", sources = ["DS-41", "DS-13", "DS-04"], rotation_days = 365, regenerate_url = "https://finnhub.io/dashboard" }
    alpha-vantage  = { provider = "Alpha Vantage", sources = ["DS-40", "DS-03"], rotation_days = 365, regenerate_url = "https://www.alphavantage.co/support/" }
    massive        = { provider = "Massive Polygon", sources = ["DS-01", "DS-42"], rotation_days = 365, regenerate_url = "https://massive.com/dashboard" }
    bea            = { provider = "BEA", sources = ["DS-24"], rotation_days = 365, regenerate_url = "https://apps.bea.gov/API/signup/" }
    census         = { provider = "Census", sources = ["DS-34"], rotation_days = 365, regenerate_url = "https://api.census.gov/data/key_signup.html" }
    api-data-gov   = { provider = "api.data.gov FCC", sources = ["DS-74"], rotation_days = 365, regenerate_url = "https://api.data.gov/signup/" }
    acled-password = { provider = "ACLED myACLED login", sources = ["DS-36"], rotation_days = 365, regenerate_url = "https://acleddata.com/" }
    # FINRA Query API needs OAuth client credentials even for public data (free Public credential).
    finra-client-id     = { provider = "FINRA", sources = ["DS-91"], rotation_days = 365, regenerate_url = "https://gateway.finra.org/" }
    finra-client-secret = { provider = "FINRA", sources = ["DS-91"], rotation_days = 365, regenerate_url = "https://gateway.finra.org/" }
  }
}

variable "key_reminder_days" {
  description = "Days before a key's due date when a reminder email is sent. Overdue keys get one email a day."
  type        = list(number)
  default     = [14, 7, 3, 1, 0]
}

variable "key_check_schedule" {
  description = "When the rotation check runs (EventBridge Scheduler expression)."
  type        = string
  default     = "cron(0 8 * * ? *)"
}

variable "key_check_timezone" {
  description = "Time zone for key_check_schedule."
  type        = string
  default     = "America/Los_Angeles"
}

# ---------------------------------------------------------------------------
# Site sign-in, preferences and jobs (2026-10 UI brief)
# ---------------------------------------------------------------------------
variable "site_origins" {
  description = "Origins allowed to call the site API (CORS), e.g. the CloudFront URL. Local dev origin is for testing only."
  type        = list(string)
  default     = ["http://localhost:8080"]
}

variable "site_callback_urls" {
  description = "Additional local Cognito sign-in redirect URLs; the CloudFront callback URL is added automatically."
  type        = list(string)
  default     = ["http://localhost:8080/"]
}

variable "site_logout_urls" {
  description = "Cognito redirect URLs after sign-out."
  type        = list(string)
  default     = ["http://localhost:8080/"]
}

variable "site_domain" {
  description = "Custom hostname for the dashboard. Production default is investor.vellamsetti.com. terraform.tfvars is not in git; Deploy production drops any site_domain assignment from the TERRAFORM_TFVARS secret so this default is what the apply uses. Set to empty only to keep the CloudFront default certificate. DNS is not created here; the registrar adds the records from acm_dns_validation_records."
  type        = string
  default     = "investor.vellamsetti.com"

  validation {
    condition     = var.site_domain == "" || can(regex("^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,}$", var.site_domain))
    error_message = "site_domain must be empty or a lowercase DNS hostname with no scheme, path or trailing dot."
  }
}

variable "redirect_cloudfront_to_custom_domain" {
  description = "Issue #103. Would 301 the *.cloudfront.net hostname to site_domain. The redirect is not implemented; this must stay false."
  type        = bool
  default     = false

  validation {
    condition     = var.redirect_cloudfront_to_custom_domain == false
    error_message = "The CloudFront hostname redirect is not implemented. Leave redirect_cloudfront_to_custom_domain false until issue #103 is decided and implemented."
  }
}

variable "jobs_image_uri" {
  description = "ECR image URI for the job Lambdas (built from Dockerfile). Leave empty until the first image is pushed; the jobs module creates nothing until then."
  type        = string
  default     = ""
}

variable "lambda_reserved_concurrency" {
  description = "Reserved concurrency per function. Null = unreserved (required on new accounts limited to 10 concurrent executions)."
  type        = number
  default     = null
}

variable "prefs_api_reserved_concurrency" {
  description = "Reserved concurrency for invdash-prefs-api. Null = fall back to lambda_reserved_concurrency (unreserved). Set to 3 only after the Lambda concurrent-executions quota increase: it cannot be set while the account cap is 10 (AWS keeps 10 unreserved)."
  type        = number
  default     = null
}

variable "max_user_tickers" {
  description = "Cap on the union of users' tickers that collectors cover (beyond TSLA, SPCX). Keeps Finnhub and Massive inside free limits."
  type        = number
  default     = 25
}

variable "enable_options_daily" {
  description = "Enable daily options snapshots from Alpaca's free indicative feed."
  type        = bool
  default     = true
}

variable "backfill_years" {
  description = "Historical price lookback. The initial backfill and new-ticker loads use this range."
  type        = number
  default     = 5

  validation {
    condition     = var.backfill_years >= 1 && var.backfill_years <= 20
    error_message = "backfill_years must be between 1 and 20."
  }
}

variable "backfill_batch_days" {
  description = "Calendar days per Yahoo historical request; smaller batches make recovery more granular."
  type        = number
  default     = 90

  validation {
    condition     = var.backfill_batch_days >= 1 && var.backfill_batch_days <= 365
    error_message = "backfill_batch_days must be between 1 and 365."
  }
}

variable "backfill_max_batches" {
  description = "Maximum historical requests per backfill invocation; remaining batches resume on the schedule."
  type        = number
  default     = 5

  validation {
    condition     = var.backfill_max_batches >= 1 && var.backfill_max_batches <= 100
    error_message = "backfill_max_batches must be between 1 and 100."
  }
}

variable "backfill_resume_schedule" {
  description = "EventBridge Scheduler expression for backfill, overriding jobs.backfill.schedule."
  type        = string
  default     = "rate(15 minutes)"
}

variable "sec_user_agent" {
  description = "User-Agent for SEC EDGAR requests, e.g. 'investor-dashboard you@example.com' (SEC requires a contact)."
  type        = string
  default     = ""
}

variable "atlanta_mpt_url" {
  description = "Direct URL of the Atlanta Fed Market Probability Tracker historical-data workbook, once confirmed."
  type        = string
  default     = ""
}

variable "kalshi_series" {
  description = "Kalshi series tickers collected for rate and CPI odds (comma-separated)."
  type        = string
  default     = "KXFEDDECISION,KXCPI"
}

variable "jobs" {
  description = "Container-image jobs: handler, schedule (ET), event triggers, size and least-privilege data access."
  type = map(object({
    handler        = string
    schedule       = string
    triggers       = list(string)
    memory         = number
    timeout        = number
    read_prefixes  = list(string)
    write_prefixes = list(string)
    api_keys       = list(string)
    reads_prefs    = bool
    # Only the release-day job creates one-off schedules. Default false so existing jobs are unchanged.
    manages_schedules = optional(bool, false)
  }))
  default = {
    # After D4 (daily close), D1 (morning macro), M1 (release days), or a price reconcile
    trend-metrics = {
      handler        = "trend_metrics.handler"
      schedule       = ""
      triggers       = ["job:D4", "job:M1", "job:RECONCILE", "job:D1", "job:BACKFILL?batches>0"]
      memory         = 2048
      timeout        = 600
      read_prefixes  = ["curated/prices_daily/", "curated/macro_daily/", "serving/trend_metrics/_lease.json"]
      write_prefixes = ["serving/trend_metrics/"]
      api_keys       = []
      reads_prefs    = true
    }
    # D1: 07:00 ET weekdays. The handler no-ops on federal holidays. First run backfills five years.
    macro-daily = {
      handler        = "macro_daily.handler"
      schedule       = "cron(0 7 ? * MON-FRI *)"
      triggers       = []
      memory         = 512
      timeout        = 300
      read_prefixes  = ["curated/macro_daily/source=fred/"]
      write_prefixes = ["raw/fred/", "curated/macro_daily/source=fred/"]
      api_keys       = ["fred"]
      reads_prefs    = false
    }
    daily-prices = {
      handler        = "daily_prices.handler"
      schedule       = "cron(45 16 ? * MON-FRI *)"
      triggers       = []
      memory         = 1024
      timeout        = 300
      read_prefixes  = ["curated/prices_daily/"]
      write_prefixes = ["curated/prices_daily/"]
      api_keys       = ["alpaca-key-id", "alpaca-secret-key"]
      reads_prefs    = true
    }
    # H2: hourly on NYSE days. Alpha Vantage stays inside 06:15–21:15 and 16 calls/day.
    news-sentiment = {
      handler        = "news_sentiment.handler"
      schedule       = "cron(15 * ? * MON-FRI *)"
      triggers       = []
      memory         = 512
      timeout        = 300 # per-ticker Finnhub + Google News for up to 27 tickers, paced
      read_prefixes  = ["curated/news_articles/", "curated/news_daily/", "serving/filings/", "curated/fund_universe/is_fund/"]
      write_prefixes = ["raw/news/", "curated/news_articles/", "curated/news_daily/", "curated/news_topics/"]
      api_keys       = ["finnhub", "alpha-vantage", "massive"]
      reads_prefs    = true
    }
    # H1: hourly bars during the NYSE session. Early-close days stop after 13:05 in the handler.
    hourly-prices = {
      handler        = "hourly_prices.handler"
      schedule       = "cron(5 10-16 ? * MON-FRI *)"
      triggers       = []
      memory         = 512
      timeout        = 120
      read_prefixes  = ["curated/prices_hourly/"]
      write_prefixes = ["raw/alpaca_bars_1h/", "curated/prices_hourly/"]
      api_keys       = ["alpaca-key-id", "alpaca-secret-key", "finnhub", "alpha-vantage"]
      reads_prefs    = true
    }
    # H3: federal business days. The 14:05 FOMC one-off waits for D1; this schedule still covers that hour.
    regulatory-feeds = {
      handler        = "regulatory_feeds.handler"
      schedule       = "cron(25 6-22 ? * MON-FRI *)"
      triggers       = []
      memory         = 512
      timeout        = 300
      read_prefixes  = ["curated/filings/", "curated/events/"]
      write_prefixes = ["raw/edgar/", "raw/regfeeds/", "curated/filings/", "curated/events/", "curated/events_daily/"]
      api_keys       = ["api-data-gov"]
      reads_prefs    = true
    }
    # D5: after the DoD daily contract post. SAM stays inside a 10-call day.
    gov-contracts = {
      handler       = "gov_contracts.handler"
      schedule      = "cron(45 17 ? * MON-FRI *)"
      triggers      = []
      memory        = 512
      timeout       = 600 # one USAspending recipient search per watchlist ticker
      read_prefixes = ["curated/contracts/", "curated/contracts_rollup/", "serving/filings/"]
      write_prefixes = [
        "raw/contracts/",
        "curated/contracts/",
        "curated/contracts_rollup/",
        "curated/contract_opportunities/",
      ]
      api_keys    = ["sam-gov"]
      reads_prefs = true
    }
    dashboard-build = {
      handler = "dashboard_build.handler"
      # Weekday batch. Job Finished events only mark the dashboard pending; this schedule publishes when pending.
      schedule = "cron(45 7,9,11,13,15,17,19,21 ? * MON-FRI *)"
      # Rebuild when a backfill ticker finishes (tickers_completed > 0), not after every batch.
      triggers = ["job:D4", "job:TREND", "job:Q1", "job:SHORT", "job:OPTIONS", "job:BACKFILL?tickers_completed>0", "job:RECONCILE", "job:H1", "job:H2", "job:H3", "job:D5", "job:M1", "job:SEC?partial", "job:FUND", "job:FUNDPROFILE"]
      memory   = 2048
      timeout  = 300
      read_prefixes = [
        "curated/prices_daily/",
        "curated/news_daily/",
        "curated/news_articles/",
        "curated/prices_hourly/",
        "curated/short_interest/",
        "curated/filings/",
        "curated/events/",
        "curated/contracts_rollup/",
        "curated/contracts/",
        "serving/trend_metrics/latest/",
        "serving/trend_metrics/ticker=",
        "curated/options_daily/",
        "serving/fundamentals_quarterly.json",
        "serving/status.json",
        "serving/dashboard-build/",
        "curated/releases/",
        "curated/release_calendar/",
        "curated/release_links/",
        "curated/macro_daily/source=fred/",
        "serving/rates/",
        "serving/filings/",
        "curated/fund_universe/",
        "curated/fund_holdings/",
        "curated/fund_profile/",
        "curated/manager_holdings/",
      ]
      write_prefixes = ["serving/dashboard.json", "serving/chart_data/", "serving/dashboard-build/", "serving/funds/", "serving/managers/"]
      api_keys       = []
      reads_prefs    = true
    }
    # Weekly safety net; D1 also schedules a one-off run the day after earnings.
    # A new watchlist ticker waits for this Monday 08:30 ET run. No ticker-added rule.
    q1-fundamentals = {
      handler        = "fundamentals.handler"
      schedule       = "cron(30 8 ? * MON *)"
      triggers       = []
      memory         = 1024
      timeout        = 300
      read_prefixes  = ["manual/fundamentals/", "curated/fundamentals_quarterly/", "curated/company_metrics/"]
      write_prefixes = ["curated/fundamentals_quarterly/", "serving/fundamentals_quarterly.json"]
      api_keys       = []
      reads_prefs    = true
    }
    # Weekday 07:15 America/New_York. The handler collects on Monday, inside an earnings
    # window (T-3 through T+5), and when H3 reports a new 8-K Item 2.02 with EX-99.1.
    # deploy.yml applies this map whenever jobs_image_uri is set. SEC_USER_AGENT is already
    # in the shared job environment. COMPANY_IR_LLM_SECRET_ID stays unset. Catalog approval
    # is a reviewed JSON edit; the job does not approve metrics.
    # A partial collect publishes outcome partial. Extract and serve match that outcome
    # as well as success, so documents that did land are still parsed. A failed collect does not.
    q2-company-ir-collect = {
      handler        = "company_ir.collect_handler"
      schedule       = "cron(15 7 ? * MON-FRI *)"
      triggers       = ["ticker-added", "job:H3"]
      memory         = 1024
      timeout        = 300
      read_prefixes  = ["raw/company_ir/", "curated/company_metrics/"]
      write_prefixes = ["raw/company_ir/"]
      api_keys       = []
      reads_prefs    = true
    }
    q2-company-ir-extract = {
      handler        = "company_ir.extract_handler"
      schedule       = ""
      triggers       = ["job:Q2C?partial"]
      memory         = 1024
      timeout        = 300
      read_prefixes  = ["raw/company_ir/", "curated/company_metrics/", "catalog/"]
      write_prefixes = ["curated/company_metrics/"]
      api_keys       = []
      reads_prefs    = true
    }
    q2-company-ir-serve = {
      handler        = "company_ir.serve_handler"
      schedule       = ""
      triggers       = ["job:Q2X?partial", "job:DEEP?partial"]
      memory         = 512
      timeout        = 120
      read_prefixes  = ["curated/company_metrics/", "serving/stock/", "catalog/", "curated/deep_dive/", "manual/deep_dive/", "curated/news_topics/", "curated/contracts_rollup/"]
      write_prefixes = ["serving/stock/"]
      api_keys       = []
      reads_prefs    = false
    }
    # Monday 08:00 ET. NHTSA SGO and ODI files, Launch Library 2, CelesTrak, the
    # California registration CSV, and AV regulator pages are public (no API key).
    # News estimates are read from the news job's rollup. Manual deep-dive entries
    # stay proposed. deploy.yml applies this map; do not terraform apply locally.
    # Timeout covers the registration CSV and the investigations zip in one run.
    deep-dive-collect = {
      handler        = "deep_dive.handler"
      schedule       = "cron(0 8 ? * MON *)"
      triggers       = ["ticker-added"]
      memory         = 1024
      timeout        = 300
      read_prefixes  = ["manual/deep_dive/", "curated/deep_dive/", "curated/company_metrics/", "curated/news_topics/"]
      write_prefixes = ["curated/deep_dive/"]
      api_keys       = []
      reads_prefs    = true
    }
    # Daily poll; writes only when FINRA publishes a new settlement date (twice a month).
    # The weekday 18:30 ET run fetches full history for any watchlist equity not yet in
    # history_complete, then stays incremental. No ticker-added rule.
    short-interest = {
      handler        = "short_interest.handler"
      schedule       = "cron(30 18 ? * MON-FRI *)"
      triggers       = []
      memory         = 512
      timeout        = 300
      read_prefixes  = ["curated/short_interest/"]
      write_prefixes = ["curated/short_interest/"]
      api_keys       = ["finra-client-id", "finra-client-secret"]
      reads_prefs    = true
    }
    # Runs five minutes after daily-prices; set enable_options_daily false to pause collection.
    options-daily = {
      handler        = "options_daily.handler"
      schedule       = "cron(50 16 ? * MON-FRI *)"
      triggers       = []
      memory         = 1024
      timeout        = 600
      read_prefixes  = []
      write_prefixes = ["curated/options_daily/"]
      api_keys       = ["alpaca-key-id", "alpaca-secret-key"]
      reads_prefs    = true
    }
    # Every 15 minutes (see backfill_resume_schedule, which overrides this expression).
    # The handler queues watchlist symbols that have no checkpoint, then resumes
    # incomplete batches. Setup still invokes it with an explicit tickers list for
    # the index ETF proxies. No ticker-added rule. reads_prefs lets that scan run.
    backfill = {
      handler        = "backfill.handler"
      schedule       = "rate(15 minutes)"
      triggers       = []
      memory         = 1024
      timeout        = 900
      read_prefixes  = ["curated/prices_daily/"]
      write_prefixes = ["curated/prices_daily/"]
      api_keys       = []
      reads_prefs    = true
    }
    # Weekday evenings: Yahoo split/dividend check; rewrites a ticker's adjusted history on a new event
    price-reconcile = {
      handler        = "price_reconcile.handler"
      schedule       = "cron(15 19 ? * MON-FRI *)"
      triggers       = []
      memory         = 1024
      timeout        = 900
      read_prefixes  = ["curated/prices_daily/"]
      write_prefixes = ["curated/prices_daily/"]
      api_keys       = []
      reads_prefs    = true
    }
    # Morning calendar bootstrap plus release-morning one-off at() schedules.
    release-day = {
      handler  = "release_day.handler"
      schedule = "cron(35 6 ? * MON-FRI *)"
      # A backfill that wrote rows rebuilds links. Idle runs (batches = 0) do not start M1.
      triggers = ["job:BACKFILL?batches>0", "job:D4", "job:RECONCILE"]
      memory   = 512
      timeout  = 300
      read_prefixes = [
        "curated/releases/",
        "curated/release_calendar/",
        "curated/macro_daily/",
        "curated/prices_daily/",
      ]
      write_prefixes = [
        "raw/releases/",
        "curated/releases/",
        "curated/release_calendar/",
        "curated/macro_daily/source=releases/",
        "curated/release_links/",
      ]
      api_keys          = ["bls", "bea", "census", "fred"]
      reads_prefs       = true
      manages_schedules = true
    }
    # Weekday 06:00 ET. The watchlist scan five-year-backfills a new ticker and at most
    # two other incomplete names that morning. Others stay incremental. No ticker-added
    # rule. SEC_USER_AGENT is already in the shared job environment. Fair access:
    # company_ir Pace (<=10 req/s) and backoff on 403/429. A partial run still rebuilds
    # the dashboard.
    sec-filings = {
      handler        = "sec_filings.handler"
      schedule       = "cron(0 6 ? * MON-FRI *)"
      triggers       = []
      memory         = 1024
      timeout        = 600
      read_prefixes  = ["raw/sec_filings/", "curated/sec_filings/"]
      write_prefixes = ["raw/sec_filings/", "curated/sec_filings/", "serving/filings/"]
      api_keys       = []
      reads_prefs    = true
    }
    # Fund holdings from SEC N-PORT (#223). Funds come only from the watchlist union.
    # A new fund ticker waits for the weekday 07:00 ET run. No ticker-added rule.
    fund-filings = {
      handler        = "fund_filings.handler"
      schedule       = "cron(0 7 ? * MON-FRI *)"
      triggers       = []
      memory         = 1024
      timeout        = 600
      read_prefixes  = ["raw/fund_filings/", "curated/fund_filings/", "curated/fund_universe/", "curated/fund_holdings/", "curated/manager_holdings/", "serving/filings/", "serving/dashboard.json"]
      write_prefixes = ["raw/fund_filings/", "curated/fund_filings/", "curated/fund_universe/", "curated/fund_holdings/", "curated/manager_holdings/"]
      api_keys       = []
      reads_prefs    = true
    }
    # Best-effort weekly Yahoo fund summaries (#223) for funds in the cached fund map.
    fund-profile = {
      handler        = "fund_profile.handler"
      schedule       = "cron(0 8 ? * MON *)"
      triggers       = []
      memory         = 512
      timeout        = 120
      read_prefixes  = ["curated/fund_universe/", "curated/fund_profile/"]
      write_prefixes = ["raw/fund_profile/", "curated/fund_profile/"]
      api_keys       = []
      reads_prefs    = false
    }
    # Rebuilds serving/status.json after every job
    status-feed = {
      handler        = "status_feed_job.handler"
      schedule       = ""
      triggers       = ["job:*"]
      memory         = 512
      timeout        = 60
      read_prefixes  = ["serving/status.json"]
      write_prefixes = ["serving/status.json"]
      api_keys       = []
      reads_prefs    = false
    }
  }
}

variable "disable_hybrido_collector_schedules" {
  description = "When true, EventBridge Scheduler schedules for the Parquet collectors re-homed to Hybrido (issue #337) are set to DISABLED in place. Lambdas, IAM, log groups, and event rules stay. Default false keeps every schedule ENABLED. Flipping this is an in-place update, not a destroy or replace. Leave it false until local collection and the upward Parquet sync are running."
  type        = bool
  default     = false
}

variable "hybrido_collector_schedules" {
  description = "Job keys whose Scheduler schedules disable in place when disable_hybrido_collector_schedules is true. Event-only migrated jobs are included so the set matches the 16 collectors; they have no schedule resource. The six JSON jobs that stay on AWS are excluded."
  type        = set(string)
  default = [
    "daily-prices",
    "hourly-prices",
    "news-sentiment",
    "regulatory-feeds",
    "gov-contracts",
    "macro-daily",
    "q1-fundamentals",
    "q2-company-ir-extract",
    "short-interest",
    "options-daily",
    "backfill",
    "price-reconcile",
    "release-day",
    "sec-filings",
    "fund-filings",
    "trend-metrics",
  ]

  validation {
    condition = length(setintersection(var.hybrido_collector_schedules, toset([
      "q2-company-ir-collect",
      "q2-company-ir-serve",
      "deep-dive-collect",
      "fund-profile",
      "dashboard-build",
      "status-feed",
    ]))) == 0
    error_message = "JSON jobs that stay on AWS must not be in hybrido_collector_schedules."
  }

  validation {
    condition     = alltrue([for name in var.hybrido_collector_schedules : contains(keys(var.jobs), name)])
    error_message = "hybrido_collector_schedules must be a subset of var.jobs."
  }
}

variable "disable_hybrido_json_job_schedules" {
  description = "When true, EventBridge Scheduler schedules for the JSON jobs (q2-company-ir-collect, deep-dive-collect, fund-profile, dashboard-build) are DISABLED in place. Event-only q2-company-ir-serve and status-feed have no schedule. Default false. Does not disable the 16 Parquet collectors and does not remove Lambdas or rules."
  type        = bool
  default     = false
}

variable "hybrido_json_job_schedules" {
  description = "Job keys whose schedules disable in place when disable_hybrido_json_job_schedules is true. Must not overlap hybrido_collector_schedules."
  type        = set(string)
  default = [
    "q2-company-ir-collect",
    "deep-dive-collect",
    "fund-profile",
    "dashboard-build",
  ]

  validation {
    condition     = length(setintersection(var.hybrido_json_job_schedules, var.hybrido_collector_schedules)) == 0
    error_message = "hybrido_json_job_schedules must not overlap hybrido_collector_schedules."
  }

  validation {
    condition     = alltrue([for name in var.hybrido_json_job_schedules : contains(keys(var.jobs), name)])
    error_message = "hybrido_json_job_schedules must be a subset of var.jobs."
  }
}

variable "disable_hybrido_job_event_rules" {
  description = "When true, EventBridge rules for TickerAdded and Job Finished chains are DISABLED in place. The rules, Lambdas, and log groups stay. Default false. Turn this on only after local_collect --follow is running, or backfill, trend-metrics, extract, dashboard-build, status-feed, and serve stop."
  type        = bool
  default     = false
}

variable "disable_hybrido_release_one_offs" {
  description = "When true, the release-day Lambda stops creating one-off Scheduler at() schedules. Schedules already created are not deleted. Default false leaves release-day's environment unchanged."
  type        = bool
  default     = false
}

variable "enable_hybrido_lake_write" {
  description = "When true, manage the Hybrido upload role, its additive write policy, and the Roles Anywhere profile. Default false creates nothing. Import the existing role before setting this, and set hybrido_trust_anchor_arn. An administrator must allow iam:PassRole to rolesanywhere.amazonaws.com first."
  type        = bool
  default     = false
}

variable "hybrido_trust_anchor_arn" {
  description = "Roles Anywhere trust anchor ARN. Required only when enable_hybrido_lake_write is true. The role trust is pinned to this ARN."
  type        = string
  default     = ""

  validation {
    condition = (
      !var.enable_hybrido_lake_write ||
      can(regex("^arn:[a-z0-9-]+:rolesanywhere:[a-z0-9-]+:[0-9]{12}:trust-anchor/[A-Za-z0-9-]+$", var.hybrido_trust_anchor_arn))
    )
    error_message = "Set hybrido_trust_anchor_arn to the Roles Anywhere trust anchor ARN before enable_hybrido_lake_write."
  }
}

variable "hybrido_certificate_cn" {
  description = "Certificate common name allowed to assume the Hybrido upload role."
  type        = string
  default     = "invdash-hybrido-parquet-sync"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", var.hybrido_certificate_cn))
    error_message = "hybrido_certificate_cn must be a single certificate common name."
  }
}

variable "enable_github_deploy" {
  description = "Create the GitHub OIDC provider and the invdash-terraform-deploy role used by .github/workflows/deploy.yml."
  type        = bool
  default     = true
}

variable "github_repository" {
  description = "GitHub owner/repo allowed to assume the deploy role."
  type        = string
  default     = "ram290476/investor-dashboard"
}

variable "github_repository_owner_id" {
  description = "Numeric ID of the GitHub repository owner, used in the deploy role's trust policy. Find it with `gh api repos/OWNER/REPO --jq .owner.id`, or in the sub_claim_prefix from `gh api repos/OWNER/REPO/actions/oidc/customization/sub`."
  type        = string
  default     = "48363891" # ram290476

  validation {
    condition     = can(regex("^[0-9]+$", var.github_repository_owner_id))
    error_message = "github_repository_owner_id must be the numeric GitHub owner ID."
  }
}

variable "github_repository_id" {
  description = "Numeric ID of the GitHub repository, used in the deploy role's trust policy. Find it with `gh api repos/OWNER/REPO --jq .id`."
  type        = string
  default     = "1403740156" # ram290476/investor-dashboard

  validation {
    condition     = can(regex("^[0-9]+$", var.github_repository_id))
    error_message = "github_repository_id must be the numeric GitHub repository ID."
  }
}

variable "github_environment" {
  description = "GitHub environment allowed to assume the deploy role. Protect it with required reviewers."
  type        = string
  default     = "production"
}

variable "github_oidc_provider_arn" {
  description = "Existing token.actions.githubusercontent.com provider ARN. Leave empty to create one (only one per account is allowed)."
  type        = string
  default     = ""
}
