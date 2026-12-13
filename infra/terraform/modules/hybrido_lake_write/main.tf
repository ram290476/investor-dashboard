# Hybrido upload role for every data job (issue #347).
#
# Created only when enable_hybrido_lake_write is true. The role
# invdash-hybrido-parquet-write already exists outside Terraform. Import it
# before that flag is set, or apply stops on EntityAlreadyExists and deletes
# nothing. prevent_destroy blocks a later flag flip from deleting the role,
# the inline policy, or the Roles Anywhere profile.
#
# The deploy role cannot pass this role to rolesanywhere.amazonaws.com. An
# administrator has to add that service to PassProjectRoles before the profile
# can be created. This module does not grant events:PutEvents. Local follow
# replaces Job Finished. PutEvents would keep the Lambda consumers as a second
# writer of the same keys. The write policy below has no events actions.

variable "name" {
  type = string
}

variable "permissions_boundary_arn" {
  description = "Workload boundary. The deploy role can edit this role only when the boundary is set."
  type        = string
}

variable "lake_bucket_arn" {
  type = string
}

variable "trust_anchor_arn" {
  description = "IAM Roles Anywhere trust anchor ARN. The trust policy is pinned to this ARN."
  type        = string

  validation {
    condition     = can(regex("^arn:[a-z0-9-]+:rolesanywhere:[a-z0-9-]+:[0-9]{12}:trust-anchor/[A-Za-z0-9-]+$", var.trust_anchor_arn))
    error_message = "trust_anchor_arn must be a Roles Anywhere trust anchor ARN."
  }
}

variable "certificate_cn" {
  description = "Certificate common name allowed to assume the role."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", var.certificate_cn))
    error_message = "certificate_cn must be a single certificate common name."
  }
}

locals {
  role_name = "${var.name}-hybrido-parquet-write"
  # Every prefix sync_parquet_to_lake.py can put. Parquet prefixes, raw objects,
  # JSON sidecars, and serving keys including dashboard.json and status.json.
  write_prefixes = [
    "curated/prices_daily",
    "curated/prices_hourly",
    "curated/news_articles",
    "curated/news_daily",
    "curated/filings",
    "curated/events",
    "curated/events_daily",
    "curated/contracts",
    "curated/contract_opportunities",
    "curated/macro_daily/source=fred",
    "curated/fundamentals_quarterly",
    "curated/company_metrics",
    "curated/short_interest",
    "curated/options_daily",
    "curated/releases",
    "curated/macro_daily/source=releases",
    "curated/sec_filings",
    "curated/fund_holdings",
    "curated/manager_holdings",
    "curated/fund_filings",
    "curated/fund_universe",
    "serving/trend_metrics",
    "curated/ingestion_runs",
    "curated/release_links",
    "curated/release_calendar",
    "curated/news_topics",
    "curated/contracts_rollup",
    "curated/deep_dive",
    "curated/fund_profile",
    "raw/company_ir",
    "raw/fund_profile",
    "raw/fred",
    "raw/news",
    "raw/alpaca_bars_1h",
    "raw/edgar",
    "raw/regfeeds",
    "raw/contracts",
    "raw/releases",
    "raw/sec_filings",
    "raw/fund_filings",
    "serving/stock",
    "serving/chart_data",
    "serving/funds",
    "serving/managers",
    "serving/filings",
    "serving/dashboard.json",
    "serving/status.json",
    "serving/fundamentals_quarterly.json",
    "serving/dashboard-build/_debounce.json",
    "serving/rates/fomc.json",
    "serving/rates/attempts.json",
  ]
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"]
    principals {
      type        = "Service"
      identifiers = ["rolesanywhere.amazonaws.com"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [var.trust_anchor_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:PrincipalTag/x509Subject/CN"
      values   = [var.certificate_cn]
    }
  }
}

resource "aws_iam_role" "write" {
  name                 = local.role_name
  description          = "Hybrido lake upload. S3 put and list only. No delete, no GetObject, no EventBridge."
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  permissions_boundary = var.permissions_boundary_arn

  lifecycle {
    prevent_destroy = true
  }
}

data "aws_iam_policy_document" "write" {
  statement {
    sid       = "PutObjects"
    actions   = ["s3:PutObject"]
    resources = [for prefix in local.write_prefixes : "${var.lake_bucket_arn}/${prefix}*"]
    condition {
      test     = "StringEquals"
      variable = "s3:x-amz-server-side-encryption"
      values   = ["AES256"]
    }
  }

  statement {
    sid       = "AbortMultipart"
    actions   = ["s3:AbortMultipartUpload"]
    resources = [for prefix in local.write_prefixes : "${var.lake_bucket_arn}/${prefix}*"]
  }

  statement {
    sid       = "ListPrefixes"
    actions   = ["s3:ListBucket"]
    resources = [var.lake_bucket_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = [for prefix in local.write_prefixes : "${prefix}*"]
    }
  }

  statement {
    sid    = "DenyDeleteAndRead"
    effect = "Deny"
    actions = [
      "s3:DeleteObject",
      "s3:DeleteObjectVersion",
      "s3:GetObject",
      "s3:GetObjectVersion",
    ]
    resources = [var.lake_bucket_arn, "${var.lake_bucket_arn}/*"]
  }
}

resource "aws_iam_role_policy" "write" {
  name   = "hybrido-all-jobs-write"
  role   = aws_iam_role.write.id
  policy = data.aws_iam_policy_document.write.json

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_rolesanywhere_profile" "write" {
  name             = local.role_name
  role_arns        = [aws_iam_role.write.arn]
  enabled          = true
  duration_seconds = 3600

  lifecycle {
    prevent_destroy = true
  }
}

output "role_arn" {
  value = aws_iam_role.write.arn
}

output "profile_arn" {
  value = aws_rolesanywhere_profile.write.arn
}
