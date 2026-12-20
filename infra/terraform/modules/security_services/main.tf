variable "name" {
  type = string
}

variable "config_recorder_status_id" {
  description = "Config recorder status from audit_logging; Security Hub controls rely on recording being on."
  type        = string
}

variable "permissions_boundary_arn" {
  description = "Permissions boundary set on every IAM role in this module (modules/workload_boundary)."
  type        = string
}

variable "lake_bucket_name" {
  type = string
}

variable "data_key_arn" {
  type = string
}

variable "enable_malware_protection" {
  type = bool
}

variable "enable_guardduty" {
  description = "Run the GuardDuty detector when true. False suspends it in place (the detector id and findings stay). Do not remove this resource or set count on it: deleting the detector drops findings for the region."
  type        = bool
  default     = false
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region
  lake_arn   = "arn:${local.partition}:s3:::${var.lake_bucket_name}"
  # Downloaded documents only. JSON market data under other raw/ prefixes is not scanned.
  # object_prefixes is an in-place update. Deleting the plan would destroy it.
  malware_document_prefixes = ["raw/company_ir/", "raw/fund_filings/"]
}

# ---------------------------------------------------------------------------
# GuardDuty detector, suspended in place when enable_guardduty is false (#354).
# enable = false keeps the detector id and existing findings. Do not delete this
# resource or set count: that destroys the detector. Paid features stay DISABLED.
# S3 data-event protection is a paid add-on and stays DISABLED in place.
# ---------------------------------------------------------------------------
resource "aws_guardduty_detector" "this" {
  #checkov:skip=CKV2_AWS_3:Single-account deployment; no AWS Organization to delegate GuardDuty to
  #checkov:skip=CKV_AWS_238:Detector is suspended in place (enable_guardduty defaults to false, issue 354). The resource stays so apply does not delete the detector or its findings.
  enable                       = var.enable_guardduty
  finding_publishing_frequency = "FIFTEEN_MINUTES"
}

resource "aws_guardduty_detector_feature" "s3" {
  detector_id = aws_guardduty_detector.this.id
  name        = "S3_DATA_EVENTS"
  status      = "DISABLED"
}

# Issue #337 cost cut (2026-12-01): keep only the detector. Every paid protection
# plan is pinned DISABLED in place (an in-place update, never a destroy).
resource "aws_guardduty_detector_feature" "lambda" {
  detector_id = aws_guardduty_detector.this.id
  name        = "LAMBDA_NETWORK_LOGS"
  status      = "DISABLED"
}

resource "aws_guardduty_detector_feature" "disabled" {
  for_each    = toset(["EBS_MALWARE_PROTECTION", "RDS_LOGIN_EVENTS", "EKS_AUDIT_LOGS"])
  detector_id = aws_guardduty_detector.this.id
  name        = each.value
  status      = "DISABLED"
}

# Malware scanning of downloaded documents only (company IR files and fund filings).
# Permissions follow the AWS-documented policy for Malware Protection for S3.
# List price is $0.09/GB scanned plus $0.215 per 1,000 objects evaluated, after
# 1 GB and 1,000 objects free per month per Region.
data "aws_iam_policy_document" "malware_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["malware-protection-plan.guardduty.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "malware" {
  statement {
    sid       = "AllowManagedRuleToSendS3EventsToGuardDuty"
    actions   = ["events:PutRule", "events:DeleteRule", "events:PutTargets", "events:RemoveTargets"]
    resources = ["arn:${local.partition}:events:${local.region}:${local.account_id}:rule/DO-NOT-DELETE-AmazonGuardDutyMalwareProtectionS3*"]
    condition {
      test     = "StringLike"
      variable = "events:ManagedBy"
      values   = ["malware-protection-plan.guardduty.amazonaws.com"]
    }
  }
  statement {
    sid       = "AllowGuardDutyToMonitorEventBridgeManagedRule"
    actions   = ["events:DescribeRule", "events:ListTargetsByRule"]
    resources = ["arn:${local.partition}:events:${local.region}:${local.account_id}:rule/DO-NOT-DELETE-AmazonGuardDutyMalwareProtectionS3*"]
  }
  statement {
    sid       = "AllowPostScanTag"
    actions   = ["s3:PutObjectTagging", "s3:GetObjectTagging", "s3:PutObjectVersionTagging", "s3:GetObjectVersionTagging"]
    resources = [for prefix in local.malware_document_prefixes : "${local.lake_arn}/${prefix}*"]
  }
  statement {
    sid       = "AllowEnableS3EventBridgeEvents"
    actions   = ["s3:PutBucketNotification", "s3:GetBucketNotification"]
    resources = [local.lake_arn]
  }
  statement {
    sid       = "AllowPutValidationObject"
    actions   = ["s3:PutObject"]
    resources = ["${local.lake_arn}/malware-protection-resource-validation-object"]
  }
  statement {
    sid       = "AllowCheckBucketOwnership"
    actions   = ["s3:ListBucket"]
    resources = [local.lake_arn]
  }
  statement {
    sid       = "AllowMalwareScan"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = [for prefix in local.malware_document_prefixes : "${local.lake_arn}/${prefix}*"]
  }
  statement {
    sid       = "AllowDecryptForMalwareScan"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [var.data_key_arn]
    condition {
      test     = "StringLike"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "malware" {
  count                = var.enable_malware_protection ? 1 : 0
  name                 = "${var.name}-guardduty-malware-s3"
  assume_role_policy   = data.aws_iam_policy_document.malware_trust.json
  permissions_boundary = var.permissions_boundary_arn
}

resource "aws_iam_role_policy" "malware" {
  count  = var.enable_malware_protection ? 1 : 0
  name   = "malware-protection-s3"
  role   = aws_iam_role.malware[0].id
  policy = data.aws_iam_policy_document.malware.json
}

# Issue #337 cost cut (2026-12-01): the Malware Protection plan for S3 was deleted with
# the AWS CLI. Forget it without planning a destroy. The IAM role and policy above are
# left as they are (no IAM changes in this cut); drop them in a follow-up if wanted.
removed {
  from = aws_guardduty_malware_protection_plan.raw

  lifecycle {
    destroy = false
  }
}

# ---------------------------------------------------------------------------
# Security Hub CSPM with the NIST SP 800-53 Rev 5 standard: continuous control
# checks plus one place for GuardDuty and Inspector findings (CA-7, RA-5).
# ---------------------------------------------------------------------------
resource "aws_securityhub_account" "this" {
  enable_default_standards  = false
  auto_enable_controls      = true
  control_finding_generator = "SECURITY_CONTROL"

  # Referencing the recorder status orders Security Hub after Config recording starts. This
  # replaces a module-wide depends_on, which deferred every data source here whenever
  # audit_logging had any pending change, and so planned a needless replacement of the NIST
  # standards subscription.
  lifecycle {
    precondition {
      condition     = var.config_recorder_status_id != ""
      error_message = "AWS Config recording must be set up (audit_logging) before Security Hub."
    }
  }
}

# Issue #337 cost cut (2026-12-01): the NIST SP 800-53 Rev 5 standard was disabled with
# the AWS CLI (it was the largest line on the bill). Security Hub itself stays on to
# aggregate GuardDuty and Inspector findings. Forget the subscription without a destroy.
removed {
  from = aws_securityhub_standards_subscription.nist_800_53

  lifecycle {
    destroy = false
  }
}

# ---------------------------------------------------------------------------
# Inspector: continuous vulnerability scanning of the container image and any
# zip-packaged Lambda functions (RA-5, SI-2).
# ---------------------------------------------------------------------------
# Issue #337 cost cut (2026-12-01): ECR only. Lambda standard scanning was disabled.
resource "aws_inspector2_enabler" "this" {
  account_ids    = [local.account_id]
  resource_types = ["ECR"]
}

resource "aws_ecr_registry_scanning_configuration" "this" {
  scan_type = "ENHANCED"

  rule {
    scan_frequency = "CONTINUOUS_SCAN"
    repository_filter {
      filter      = "*"
      filter_type = "WILDCARD"
    }
  }

  depends_on = [aws_inspector2_enabler.this]
}

# ---------------------------------------------------------------------------
# Account guardrails (AC-3, AC-6, CM-6, CM-7, IA-5)
# ---------------------------------------------------------------------------
resource "aws_accessanalyzer_analyzer" "external" {
  analyzer_name = "${var.name}-external-access"
  type          = "ACCOUNT"
}

resource "aws_s3_account_public_access_block" "this" {
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_ebs_encryption_by_default" "this" {
  enabled = true
}

# EC2.2: the default VPC in us-west-1 (vpc-062cf5b40615b0450) and its default
# security group were deleted manually on 2026-10-28 (#327). Forget the adopted
# group without a destroy: the group no longer exists in AWS.
removed {
  from = aws_default_security_group.default

  lifecycle {
    destroy = false
  }
}

# Applies only to IAM users; people should sign in through IAM Identity Center with MFA.
resource "aws_iam_account_password_policy" "this" {
  #checkov:skip=CKV_AWS_9:NIST SP 800-63B and FedRAMP Rev 5 IA-5(1) drop forced periodic expiry; people sign in via Identity Center with MFA
  minimum_password_length        = 15
  password_reuse_prevention      = 24
  require_lowercase_characters   = true
  require_uppercase_characters   = true
  require_numbers                = true
  require_symbols                = true
  allow_users_to_change_password = true
}

output "guardduty_detector_id" {
  value = aws_guardduty_detector.this.id
}
