"""#354: nine low-score CloudWatch alarms leave Terraform. Ten stay. Autoscaling stays.

The prefs API log metric filters for the dropped codes stay. They are free, and
removing them would be extra destroys.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "infra" / "terraform"
USER_PREFS = (ROOT / "modules" / "user_prefs" / "main.tf").read_text()
OBSERVABILITY = (ROOT / "modules" / "observability" / "main.tf").read_text()
US_EAST_1 = (ROOT / "modules" / "us_east_1" / "main.tf").read_text()

REMOVED_PREFS_CODES = (
    "STS_UNAVAILABLE",
    "PREFS_STORE_UNAVAILABLE",
    "SERVING_DOCUMENT_INVALID",
    "CATALOG_WRITE_FAILED",
    "TICKER_ADDED_PUBLISH_FAILED",
)
KEPT_PREFS_CODES = ("SERVING_READ_FAILED", "INTERNAL")


def _resource(text: str, address: str) -> str:
    start = text.index(address)
    depth = 0
    begun = False
    for index, char in enumerate(text[start:], start):
        if char == "{":
            depth += 1
            begun = True
        elif char == "}":
            depth -= 1
            if begun and depth == 0:
                return text[start : index + 1]
    raise AssertionError(f"unterminated {address}")


def _local_block(text: str, name: str) -> str:
    marker = f"{name} = {{"
    start = text.index(marker)
    depth = 0
    begun = False
    for index, char in enumerate(text[start:], start):
        if char == "{":
            depth += 1
            begun = True
        elif char == "}":
            depth -= 1
            if begun and depth == 0:
                return text[start : index + 1]
    raise AssertionError(f"unterminated {name}")


def test_throttle_alarms_are_gone_and_autoscaling_stays():
    assert 'resource "aws_cloudwatch_metric_alarm" "prefs_throttle"' not in USER_PREFS
    assert "user-prefs-${each.key}-throttle" not in USER_PREFS
    assert "ReadThrottleEvents" not in USER_PREFS
    assert "WriteThrottleEvents" not in USER_PREFS
    for address in (
        'resource "aws_appautoscaling_target" "prefs_read"',
        'resource "aws_appautoscaling_policy" "prefs_read"',
        'resource "aws_appautoscaling_target" "prefs_write"',
        'resource "aws_appautoscaling_policy" "prefs_write"',
    ):
        block = _resource(USER_PREFS, address)
        assert "TargetTrackingScaling" in block or "dynamodb:table:" in block


def test_prefs_api_alarms_keep_two_codes_and_filters_keep_all_seven():
    metrics = _local_block(USER_PREFS, "prefs_api_error_metrics")
    alarms = _local_block(USER_PREFS, "prefs_api_error_alarms")
    for code in REMOVED_PREFS_CODES + KEPT_PREFS_CODES:
        assert code in metrics
    for code in REMOVED_PREFS_CODES:
        assert code not in alarms
    for code in KEPT_PREFS_CODES:
        assert code in alarms
    assert 'for_each       = local.prefs_api_error_metrics' in _resource(
        USER_PREFS, 'resource "aws_cloudwatch_log_metric_filter" "prefs_api_error"'
    )
    alarm = _resource(USER_PREFS, 'resource "aws_cloudwatch_metric_alarm" "prefs_api_error"')
    assert "for_each            = local.prefs_api_error_alarms" in alarm
    assert 'resource "aws_cloudwatch_metric_alarm" "api_5xx"' in USER_PREFS
    assert "${var.name}-site-api-5xx" in USER_PREFS


def test_observability_drops_two_base_alarms_and_keeps_the_rest():
    base = _local_block(OBSERVABILITY, "base_alarms")
    assert "lambda-throttles" not in base
    assert "rate-limit-headroom" not in base
    for key in (
        "lambda-errors",
        "dlq-not-empty",
        "stale-p1-source",
        "freshness-slo-burn",
        "dashboard-payload-size",
    ):
        assert key in base
    assert 'resource "aws_cloudwatch_metric_alarm" "failed_runs"' in OBSERVABILITY
    assert "${var.name}-failed-runs" in OBSERVABILITY
    assert re.search(r'alarm_name\s+=\s+"\$\{var\.name\}-cloudfront-5xx"', US_EAST_1)
    assert 'label = "20% headroom"' in OBSERVABILITY
    assert 'label = "alarm"' not in OBSERVABILITY
