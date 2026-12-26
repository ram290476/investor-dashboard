# Regression test for deploy #199: every count and for_each must be decidable at
# plan time on a fresh stack. Mock providers leave computed attributes (ARNs, IDs)
# unknown during plan, so a count that reads one fails here with
# "Invalid count argument" just as the production plan did.
#
# Run: terraform init -backend=false && terraform test

mock_provider "aws" {

  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_region" {
    defaults = { region = "us-west-1", name = "us-west-1" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

mock_provider "aws" {
  alias = "dr"

  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_region" {
    defaults = { region = "us-west-2", name = "us-west-2" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

mock_provider "aws" {
  alias = "us_east_1"

  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_region" {
    defaults = { region = "us-east-1", name = "us-east-1" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

mock_provider "aws" {
  alias = "untagged"

  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_region" {
    defaults = { region = "us-west-1", name = "us-west-1" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

# The root module imports AWSServiceRoleForConfig. Mock providers refuse that
# import unless the test overrides the resource.
override_resource {
  target = module.audit_logging.aws_iam_service_linked_role.config
}

mock_provider "archive" {}

variables {
  alert_emails   = ["ops@example.com"]
  alert_sms_e164 = "+14155552671"
  jobs_image_uri = "123456789012.dkr.ecr.us-west-1.amazonaws.com/invdash/jobs:test"
  health_url     = "https://example.com/health.json"
}

run "plan_with_every_alert_path_on" {
  command = plan

  variables {
    enable_cloudfront_alarms = true
  }

  # Issue #345: the monthly cost cap is $15. Alert thresholds stay 80% actual
  # and 100% forecast. This run does not set monthly_budget_usd, so the assert
  # checks the variable default as planned on aws_budgets_budget.monthly.
  assert {
    condition = (
      var.monthly_budget_usd == 15
      && module.observability.monthly_budget.limit_amount == "15"
      && module.observability.monthly_budget.limit_unit == "USD"
      && module.observability.monthly_budget.time_unit == "MONTHLY"
      && length(module.observability.monthly_budget.notifications) == 2
      && length([
        for note in module.observability.monthly_budget.notifications : note
        if note.comparison_operator == "GREATER_THAN"
        && note.threshold_type == "PERCENTAGE"
        && note.notification_type == "ACTUAL"
        && note.threshold == 80
      ]) == 1
      && length([
        for note in module.observability.monthly_budget.notifications : note
        if note.comparison_operator == "GREATER_THAN"
        && note.threshold_type == "PERCENTAGE"
        && note.notification_type == "FORECASTED"
        && note.threshold == 100
      ]) == 1
    )
    error_message = "Monthly budget must be 15 USD with email at 80% actual and 100% forecast."
  }
}

run "plan_with_optional_alert_paths_off" {
  command = plan

  variables {
    enable_cloudfront_alarms = false
    alert_notifier_enabled   = false
    alert_sms_e164           = ""
    jobs_image_uri           = ""
    health_url               = ""
  }
}

run "plan_with_cloudfront_alarm_but_notifier_off" {
  command = plan

  variables {
    enable_cloudfront_alarms = true
    alert_notifier_enabled   = false
  }
}

# The job role policy is the overlap of these prefixes and the workload permissions
# boundary. Launch Library 2 and CelesTrak add no IAM action: the functions run
# outside a VPC and the HTTP client already allowlists those hosts.
run "deep_dive_lake_prefixes_stay_least_privilege" {
  command = plan

  assert {
    condition     = contains(var.jobs["news-sentiment"].write_prefixes, "curated/news_topics/")
    error_message = "news-sentiment must be allowed to write curated/news_topics/."
  }

  assert {
    condition     = contains(var.jobs["news-sentiment"].write_prefixes, "curated/") == false
    error_message = "news-sentiment must not be granted the whole curated/ tree."
  }

  assert {
    condition = (
      contains(var.jobs["deep-dive-collect"].read_prefixes, "curated/company_metrics/")
      && contains(var.jobs["deep-dive-collect"].read_prefixes, "curated/news_topics/")
    )
    error_message = "deep-dive-collect must read company metrics and the news rollup."
  }

  assert {
    condition     = join(",", var.jobs["deep-dive-collect"].write_prefixes) == "curated/deep_dive/"
    error_message = "deep-dive-collect must write only curated/deep_dive/."
  }

  assert {
    condition     = length(var.jobs["deep-dive-collect"].api_keys) == 0
    error_message = "Launch Library 2 and CelesTrak use no API key."
  }

  assert {
    condition = (
      contains(var.jobs["q2-company-ir-serve"].read_prefixes, "curated/news_topics/")
      && join(",", var.jobs["q2-company-ir-serve"].write_prefixes) == "serving/stock/"
    )
    error_message = "company-IR serve may read the news rollup and must still write only serving/stock/."
  }
}

# Issue #337: disabling Hybrido collector schedules is an in-place state change.
# The schedule resources stay in the plan (for_each is unchanged). JSON jobs stay ENABLED.
run "hybrido_collector_schedules_stay_enabled_by_default" {
  command = plan

  assert {
    condition     = var.disable_hybrido_collector_schedules == false
    error_message = "disable_hybrido_collector_schedules must default to false."
  }

  assert {
    condition     = module.jobs.schedule_states["daily-prices"] == "ENABLED"
    error_message = "daily-prices must stay ENABLED when the Hybrido flag is false."
  }

  assert {
    condition     = module.jobs.schedule_states["dashboard-build"] == "ENABLED"
    error_message = "dashboard-build must stay ENABLED."
  }

  assert {
    condition     = module.jobs.schedule_states["q2-company-ir-collect"] == "ENABLED"
    error_message = "Q2C must stay ENABLED. It is not a migrated Parquet collector."
  }
}

run "hybrido_collector_schedules_disable_in_place" {
  command = plan

  variables {
    disable_hybrido_collector_schedules = true
  }

  assert {
    condition     = module.jobs.schedule_states["daily-prices"] == "DISABLED"
    error_message = "daily-prices schedule must disable in place."
  }

  assert {
    condition     = module.jobs.schedule_states["backfill"] == "DISABLED"
    error_message = "backfill schedule must disable in place."
  }

  assert {
    condition     = module.jobs.schedule_states["release-day"] == "DISABLED"
    error_message = "release-day schedule must disable in place."
  }

  assert {
    condition     = module.jobs.schedule_states["macro-daily"] == "DISABLED"
    error_message = "macro-daily schedule must disable in place."
  }

  assert {
    condition     = module.jobs.schedule_states["dashboard-build"] == "ENABLED"
    error_message = "dashboard-build stays scheduled on AWS."
  }

  assert {
    condition     = module.jobs.schedule_states["q2-company-ir-collect"] == "ENABLED"
    error_message = "Q2C stays scheduled on AWS."
  }

  assert {
    condition     = module.jobs.schedule_states["deep-dive-collect"] == "ENABLED"
    error_message = "deep-dive-collect stays scheduled on AWS."
  }

  assert {
    condition     = module.jobs.schedule_states["fund-profile"] == "ENABLED"
    error_message = "fund-profile stays scheduled on AWS."
  }

  assert {
    condition     = contains(keys(module.jobs.schedule_states), "trend-metrics") == false
    error_message = "trend-metrics is event-only and must not gain or lose a schedule resource."
  }

  assert {
    condition     = contains(keys(module.jobs.schedule_states), "q2-company-ir-extract") == false
    error_message = "q2-company-ir-extract is event-only and must not gain or lose a schedule resource."
  }

  assert {
    condition     = contains(keys(module.jobs.schedule_states), "daily-prices")
    error_message = "daily-prices schedule resource must remain when disabled."
  }
}

run "hybrido_extra_flags_stay_off_and_do_not_create_the_role" {
  command = plan

  assert {
    condition = (
      var.disable_hybrido_json_job_schedules == false
      && var.disable_hybrido_job_event_rules == false
      && var.disable_hybrido_release_one_offs == false
      && var.enable_hybrido_lake_write == false
    )
    error_message = "JSON schedule, event-rule, release one-off, and lake-write flags must default to false."
  }

  assert {
    condition     = length(module.hybrido_lake_write) == 0
    error_message = "The Hybrido upload role must not be planned while enable_hybrido_lake_write is false."
  }

  assert {
    condition     = module.jobs.event_rule_states["status-feed--job-any"] == null
    error_message = "Job Finished rules stay unset (ENABLED) while disable_hybrido_job_event_rules is false."
  }

  assert {
    condition     = contains(keys(module.jobs.event_rule_states), "backfill--ticker-added") == false
    error_message = "Backfill must not have a ticker-added rule. The 15-minute schedule picks up new watchlist tickers."
  }

  assert {
    condition     = module.jobs.event_rule_states["deep-dive-collect--ticker-added"] == null
    error_message = "TickerAdded rules that remain stay unset while the event-rule flag is false."
  }

  assert {
    condition     = module.jobs.release_day_disables_one_offs == false
    error_message = "release-day must keep creating one-off schedules until its flag is set."
  }
}

run "hybrido_json_schedules_disable_without_touching_parquet_jobs" {
  command = plan

  variables {
    disable_hybrido_json_job_schedules = true
  }

  assert {
    condition     = module.jobs.schedule_states["dashboard-build"] == "DISABLED"
    error_message = "dashboard-build schedule must disable in place."
  }

  assert {
    condition     = module.jobs.schedule_states["q2-company-ir-collect"] == "DISABLED"
    error_message = "Q2C schedule must disable in place."
  }

  assert {
    condition     = module.jobs.schedule_states["daily-prices"] == "ENABLED"
    error_message = "The JSON flag must not disable Parquet collector schedules."
  }
}

run "hybrido_event_rules_disable_in_place" {
  command = plan

  variables {
    disable_hybrido_job_event_rules  = true
    disable_hybrido_release_one_offs = true
  }

  assert {
    condition     = module.jobs.event_rule_states["q2-company-ir-extract--job-Q2C-partial"] == "DISABLED"
    error_message = "The Q2C partial rule must disable in place so extract is not a second writer."
  }

  assert {
    condition     = module.jobs.event_rule_states["status-feed--job-any"] == "DISABLED"
    error_message = "The status-feed rule must disable in place."
  }

  assert {
    condition     = contains(keys(module.jobs.event_rule_states), "backfill--ticker-added") == false
    error_message = "Disabling event rules must not recreate the removed backfill ticker-added rule."
  }

  assert {
    condition     = module.jobs.event_rule_states["deep-dive-collect--ticker-added"] == "DISABLED"
    error_message = "A remaining TickerAdded rule must disable in place."
  }

  assert {
    condition     = contains(keys(module.jobs.event_rule_states), "trend-metrics--job-D4")
    error_message = "Disabling a rule must not remove it."
  }

  assert {
    condition     = module.jobs.schedule_states["daily-prices"] == "ENABLED"
    error_message = "Disabling event rules must not disable schedules."
  }

  assert {
    condition     = module.jobs.release_day_disables_one_offs == true
    error_message = "release-day must set DISABLE_RELEASE_ONE_OFFS when that flag is true."
  }
}
