# Investor Dashboard: deployment and operations

This guide describes the deployable parts currently present in this repository and calls out
work that is not yet implemented. The documented target architecture is AWS Lambda/EventBridge,
an S3 data lake, Terraform, Cognito and a CloudFront-hosted site.

## Current architecture and scope

```text
Browser --HTTPS--> CloudFront --> private S3 static site
   |                                |
   +-- Cognito PKCE sign-in         +-- config.json (public identifiers only)
   |
   +-- Bearer access token --> HTTP API + Cognito JWT authorizer
                                  |-- /prefs --> per-user DynamoDB
                                  |-- /dashboard, /status --> read-only S3 serving JSON

EventBridge Scheduler / events --> container-image Lambda jobs --> S3 raw/curated/serving
                                              |                     |
                                              +--> job status events +--> dashboard snapshot
```

Terraform provisions the encrypted and versioned data lake, audit/security services, monitoring,
API, Cognito pool, private static-site bucket and CloudFront distribution. The browser site is
zero-build HTML/CSS/JavaScript. It implements the repository's dark desktop/mobile direction;
this deliberately avoids introducing a frontend build toolchain, but differs from the architecture
document's proposed TypeScript/Vite/Svelte implementation.

The currently wired data jobs include hourly/daily prices, news/sentiment, regulatory feeds,
government contracts, daily FRED macro (`D1`), release-day data/calendar (`M1`),
Yahoo historical prices (`backfill`), trend metrics, quarterly fundamentals, short interest,
options, SEC filing metadata for every watchlist ticker, status-feed updates and dashboard
snapshot building. The key-rotation checker is a
separate Lambda. The job map and schedules live in `infra/terraform/variables.tf`.

This is not yet the complete source catalog implementation: the architecture lists additional
company-specific, weekly and annual collectors that are not wired here. Planned D2/D3/W1
jobs are not listed as failing collectors in the status feed. D1 and M1 are implemented;
see the [issue #26 remediation plan and schema](trend-serving.md) for collector/serving gaps.
Do not treat missing metrics or a successful deployment as proof that every catalog source is
being refreshed. The external freshness canary remains disabled until a safe public health
document and publisher are configured.

## Prerequisites and configuration

### Local tools

Install Terraform `>=1.10`, AWS CLI v2, Docker with Buildx, Python 3.12 and Git. Authenticate
to the intended AWS account with MFA; use a dedicated deployment role or IAM Identity Center,
not long-lived IAM user keys.

### Terraform variables and secrets

1. Copy `infra/terraform/terraform.tfvars.example` to `infra/terraform/terraform.tfvars`. Set at least the alert
   recipient email addresses and a valid SEC contact User-Agent before enabling SEC collectors.
2. For remote state, create a versioned, encrypted, private S3 state bucket, then copy
   `infra/terraform/backend.tf.example` to `infra/terraform/backend.tf` and fill in the bucket and region. Enable S3
   native locking as shown. Do not commit either generated file.
3. API credentials are not Terraform variables and must not be put in the static site or Git.
   Provision them with `infra/terraform/scripts/rotate-key.sh <key-name>`; the script stores values in
   SSM Parameter Store as SecureStrings. Grant the job roles access only to their declared keys.
4. `api_keys` in Terraform is metadata (provider, source IDs and rotation interval), not secret
   values. The static site's `config.json` contains only the API URL and public Cognito client
   identifiers; never add credentials or tokens to it.

Use environment-specific tfvars and state for staging and production. Review the plan before
applying, particularly account-level services, deletion protection, audit retention and regional
resources.

## Provision and update infrastructure

From `infra/terraform/`:

```sh
terraform fmt -recursive
terraform init
terraform validate
terraform plan -out tfplan
terraform apply tfplan
```

The static-site module creates a private, versioned S3 bucket, CloudFront Origin Access Control,
HTTPS-only CloudFront distribution, SPA fallback routing and security response headers. The site
URL, bucket name and distribution ID are available through `terraform output -json site`.
`public_url` is the custom domain when `site_domain` is set, and the CloudFront URL otherwise.
CloudFront invalidations are required after publishing a new site version.

Terraform outputs may be inspected with:

```sh
terraform output
terraform output -json site_runtime_config
terraform output -json acm_dns_validation_records
terraform output -json cognito
terraform output -raw ecr_repository_url
```

Confirm infrastructure health in the AWS Console or with the relevant AWS CLI services:
CloudFormation/Terraform state, CloudFront distribution status, S3 public-access blocks,
Lambda state, EventBridge schedules, Cognito pool status, CloudWatch alarms, and the SNS
subscription confirmation emails. Each alert address gets three: the ops and security topics in the
primary region and the CloudFront alarm topic in us-east-1 (`terraform output cloudfront_alarm_topic_arn`).
The CloudFront alarm and the IAM/sign-in forwarding rules are in us-east-1, so look there in the console.
The optional dashboard certificate is also in us-east-1; see [Custom domain](#custom-domain).

## Custom domain

`https://investor.vellamsetti.com` is the dashboard address in the README. `site_domain` defaults to that hostname. `terraform.tfvars` is not committed; Deploy production writes the `TERRAFORM_TFVARS` secret to that file and removes any `site_domain` assignment, so the variable default is what the apply uses. DNS for `vellamsetti.com` is at **GoDaddy, not Route 53**. Terraform does not create DNS records. It requests an ACM certificate in us-east-1 and prints the validation CNAME on `acm_dns_validation_records` and, as soon as the certificate exists, as `ACM_VALIDATION_CNAME` in the deploy log.

Do not set `redirect_cloudfront_to_custom_domain`. It must stay `false`. [Issue #103](https://github.com/ram290476/investor-dashboard/issues/103) decides whether the plain `*.cloudfront.net` hostname should redirect to the custom domain. This stack does not install that redirect.

### GoDaddy records

Ram adds these in the GoDaddy DNS panel for `vellamsetti.com`. Terraform will not.

1. **ACM validation CNAME.** After the certificate exists, copy the single object from `terraform output -json acm_dns_validation_records`. Type is `CNAME`. At GoDaddy the host is `name` without the zone suffix (GoDaddy appends `.vellamsetti.com`); the points-to value is `value`. Drop a trailing dot if GoDaddy rejects it. The name and value are known only after ACM creates the certificate, so they are not listed here.
2. **Alias CNAME.** Host `investor`, type `CNAME`, value `dbkmugvl0zmt0.cloudfront.net`. Confirm that host still matches `terraform output -json site` → `domain_name` before saving it.
3. **Remove URL forwarding** for `investor.vellamsetti.com`. GoDaddy forwarding currently answers with `301` to `http://dbkmugvl0zmt0.cloudfront.net/auth/callback`. A CNAME does not replace that forwarder; delete the forwarding rule.

### Order

The validation CNAME has to exist before ACM will issue the certificate, and CloudFront will not attach an alias until the certificate is issued. `deploy.yml` applies the whole stack and will wait on `aws_acm_certificate_validation` (up to 45 minutes, inside a 55-minute job). The production default is already `investor.vellamsetti.com`, so the next Deploy production creates the certificate and waits. Add the `ACM_VALIDATION_CNAME` from that log at GoDaddy while the job is still running.

1. Leave `site_domain` out of the GitHub `TERRAFORM_TFVARS` secret. Deploy production removes that assignment and uses the variable default `investor.vellamsetti.com`. An apply that sets `site_domain` to empty deletes the certificate.
2. As an administrator, create only the certificate (this does not wait for DNS):

   ```sh
   terraform apply -target='module.site_hosting.aws_acm_certificate.site[0]'
   terraform output -json acm_dns_validation_records
   ```

3. Add the validation CNAME at GoDaddy. Wait until the certificate in **us-east-1** is `ISSUED` (`aws acm describe-certificate --region us-east-1`).
4. Remove the GoDaddy forwarding rule and add the `investor` CNAME. Until the alias exists, CloudFront can answer that hostname with 403. The forwarder is the bug this replaces; the CloudFront URL keeps serving the site.
5. Leave the production `TERRAFORM_TFVARS` secret without a `site_domain` line. Deploy production removes that assignment and uses the variable default.
6. Run a full apply (Deploy production). If the certificate is already issued, validation finishes immediately. The apply then, still in us-west-1 except for the certificate:
   - sets the CloudFront alias and `TLSv1.2_2021` (`sni-only`)
   - adds `https://investor.vellamsetti.com/auth/callback` to Cognito callbacks and `https://investor.vellamsetti.com/` to logout URLs, and keeps the CloudFront URLs
   - adds `https://investor.vellamsetti.com` to API CORS
   - writes `config.json` `callbackUrl` / `logoutUrl` from `public_url` (the custom domain). The CloudFront URLs stay registered so a previous config still signs in

The response-headers policy does not need a change. `connect-src` allows `'self'`, `https://*.amazoncognito.com` and `https://*.execute-api.<region>.amazonaws.com`. `form-action` allows `'self'` and `https://*.amazoncognito.com`. On the custom domain, `'self'` is that origin.

### Checks after the alias and DNS are in place

```sh
curl -sI https://investor.vellamsetti.com/
curl -sI http://investor.vellamsetti.com/
openssl s_client -connect investor.vellamsetti.com:443 -tls1_2 </dev/null
openssl s_client -connect investor.vellamsetti.com:443 -tls1 </dev/null
openssl s_client -connect investor.vellamsetti.com:443 -tls1_1 </dev/null
```

`https://` should be `200` from CloudFront (`x-amz-cf-id` present) with no redirect to `http://` or to `*.cloudfront.net`. `http://` should redirect to `https://investor.vellamsetti.com/`. TLS 1.2 should negotiate; TLS 1.0 and 1.1 should be refused. Sign-in should return to `https://investor.vellamsetti.com/auth/callback`, and sign-out to `https://investor.vellamsetti.com/`. A preflight from that origin should pass CORS, and `https://dbkmugvl0zmt0.cloudfront.net/` should still load (it is not redirected).

## GitHub Actions CI/CD

`.github/workflows/ci.yml` runs Python lint/tests, dependency audit, browser-JavaScript syntax
validation, Terraform format/validation, deploy-guard shell tests, an arm64 Lambda image build
and Checkov. It runs on pull requests and pushes to `main`.

`.github/workflows/deploy.yml` runs only after a successful `main` CI push, or by manual
dispatch from `main`. A manual run honors the `production` environment variable
`DEPLOY_ALLOW_DESTROY` only when that value is exactly `true`. Leave the variable unset.
An automatic run after CI ignores it even if it is still set. Protect the GitHub
`production` environment with required reviewers and branch restrictions; the environment gate
is what prevents an unreviewed production apply.
Configure:

### One-time setup

1. **Create the deploy role (administrator, once).** Terraform's `github_deploy` module creates
   three things:
   - the account's GitHub OIDC provider (`token.actions.githubusercontent.com`, audience
     `sts.amazonaws.com`);
   - the `invdash-terraform-deploy` role;
   - the `invdash-workload-boundary` permissions boundary, set on every `invdash-*` role.

   Apply it from a workstation signed in with AdministratorAccess; CI can't create its own role.
   If the account already has a GitHub OIDC provider, set `github_oidc_provider_arn` instead of
   creating a second one.
2. **Protect the environment.** In GitHub, open Settings → Environments → `production`.
   - Add **required reviewers** (Ram). This approval is the only human gate before
     `terraform apply -auto-approve` runs in CI.
   - Set deployment branches to **`main` only**.
3. **Add these values to the `production` environment** (environment-level, not repository-level):

| Name | Kind | Value and where it comes from |
| --- | --- | --- |
| `AWS_REGION` | Variable | `us-west-1` (must match Terraform `region`). |
| `AWS_DEPLOY_ROLE_ARN` | Secret | `terraform output -raw github_deploy_role_arn`, i.e. `arn:aws:iam::308639168050:role/invdash-terraform-deploy`. |
| `TF_BACKEND_CONFIG` | Secret | The full contents of the local `infra/terraform/backend.tf` (the `backend "s3"` block for bucket `invdash-tfstate-308639168050`, key `investor-dashboard/infra.tfstate`, region `us-west-1`, `encrypt = true`, `use_lockfile = true`). |
| `TERRAFORM_TFVARS` | Secret | The full contents of the local `infra/terraform/terraform.tfvars`, **plus** `sec_user_agent = "investor-dashboard <contact email>"`. Leave out `jobs_image_uri`; the workflow sets it for each image. Never put provider API keys here; they live in SSM (`rotate-key.sh`). |

The workflow checks that all four exist and fails with a clear message if one is missing.
This repository is public, so its workflow logs are public too. The workflow masks every e-mail
address found in `TERRAFORM_TFVARS` before Terraform runs. Any other value in that secret may
appear in plan output, so keep only non-sensitive settings in it.

`monthly_budget_usd` defaults to 15 (email at 80% of actual spend and 100% of the forecast).
Deploy production writes `TERRAFORM_TFVARS` to `infra/terraform/terraform.tfvars` and removes
only a `site_domain` assignment. A `monthly_budget_usd` line in that secret overrides the
default. If the secret still sets `monthly_budget_usd = 40`, the applied budget stays 40
until the secret is changed to 15. The secret's value is not in this repository.

`DEPLOY_ALLOW_DESTROY` is not one of those four, and the deploy does not require it. Leave it
unset on the `production` environment. Only someone who can edit that environment can set it.
Setting it does not by itself deploy anything: set it to `true`, dispatch **Deploy production**
from `main`, then unset it (or set it to `false`) as soon as that run has started. A later
automatic deploy still ignores the variable.

### Who can assume the deploy role

The role's trust policy requires all of the following from the GitHub OIDC token (all `StringEquals`, exact values, no wildcards):

| Claim | Required value |
| --- | --- |
| `aud` | `sts.amazonaws.com` |
| `sub` | `repo:ram290476@48363891/investor-dashboard@1403740156:environment:production` **or** `repo:ram290476/investor-dashboard:environment:production` |
| `repository_id` | `1403740156` |
| `repository_owner_id` | `48363891` |
| `ref` | `refs/heads/main` |
| `job_workflow_ref` | `ram290476/investor-dashboard/.github/workflows/deploy.yml@refs/heads/main` |

- **`sub` format.** GitHub puts immutable owner and repository IDs in the default `sub` for repositories created after 2026-07-15, and for repositories that opt in. This repository was created on 2026-10-04 and uses that format: `gh api repos/ram290476/investor-dashboard/actions/oidc/customization/sub` reports `use_immutable_subject: true` and prefix `repo:ram290476@48363891/investor-dashboard@1403740156`. The older name-only form is also accepted, so a GitHub-side rollback doesn't lock deploys out.
- **Why the ID conditions.** On their own, names can be reused by a different account or repository later. The `repository_id` and `repository_owner_id` conditions ensure that even the name-only `sub` only matches this repository.
- **Where the IDs come from.** They're Terraform variables `github_repository_owner_id` and `github_repository_id`, with defaults of this repository's values. To get them, run `gh api repos/OWNER/REPO --jq '.owner.id, .id'`.
- **Branch.** `sub` alone doesn't restrict the branch: when a job uses an environment, `sub` contains only the repository and environment. The `ref` condition is what AWS enforces for the branch. `workflow_run` runs (after CI on `main`) always run on the default branch, and `workflow_dispatch` runs use the branch they were started from, which must be `main`.
- **Workflow file.** `job_workflow_ref` ties the role to the deploy workflow file as it exists on `main`. For a workflow that isn't reusable, it equals `workflow_ref` and is name-based: GitHub adds the IDs only to `sub`. A token from this repository confirmed this on 2026-10-06.
- **Supported keys.** AWS STS has evaluated GitHub's `ref`, `job_workflow_ref`, `repository_id` and `repository_owner_id` claims since February 2026.

Defense in depth, configured outside AWS:

- the `production` deployment-branch rule (`main` only);
- required reviewers;
- the workflow's own `if:` guard (dispatch from `main`, or a successful CI push to `main`).

If a deploy fails at `configure-aws-credentials` with `Not authorized to perform sts:AssumeRoleWithWebIdentity`, CloudTrail's failed `AssumeRoleWithWebIdentity` event shows the `sub` GitHub sent (in `userIdentity.userName`); compare it with the table above. Changing the trust policy needs an administrator apply, because CI can't modify this role.

#### Jobs image URI and empty-image applies

`module.jobs` creates nothing when `jobs_image_uri` is empty (`enabled_jobs = {}`). A full apply
with an empty URI therefore **destroys** every job Lambda, schedule, trigger and IAM role that
already exists.

The deploy workflow must never pass an empty `jobs_image_uri` once jobs exist:

1. **Bootstrap only** (no ECR repository in state, and no job Lambdas either): one apply with an
   empty URI creates the lake/ECR and the rest of the base stack.
2. **Every later run:** skip that bootstrap apply, build/push a new image, then apply once with
   that image URI. The workflow also refuses to apply if `JOBS_IMAGE_URI` is unset.

The bootstrap check writes `terraform state list` to a file and compares addresses in bash
(`scripts/decide-bootstrap.sh`). Do not pipe that list, or a `printf` of it, into `grep -q`
under `set -o pipefail`. `grep -q` exits at the first match and SIGPIPEs the writer; the
pipeline status is non-zero even though the address is present, and the workflow treats that
as "not in state". Deploy 37496345092 failed that way on `terraform state list | grep -q`.
Deploy 38137774464 (11 Oct 2026, 05:02 PT, commit `f1f5af6`) failed the same way on
`printf | grep -q`: the guard took the empty-image path, Terraform destroyed 201 job
resources (Lambdas, roles, rules, schedules, and log groups), and the second apply recreated
them, which deleted the retained CloudWatch log events.

If `terraform state list` fails, the deploy aborts. An empty list is the only signal for a
first-time bootstrap. A failed list is not an empty state.

Before either apply, including the first-time bootstrap apply, `scripts/plan-guard.sh` runs
`terraform plan -detailed-exitcode -out=tfplan` and `scripts/check-plan-destroys.sh` reads
`terraform show -json` of that same file. The apply is `terraform apply tfplan`. It is never
a second `apply -var`. The gate aborts when any managed resource change includes the action
`delete`: a plain delete, or a replace in either order (`delete` then `create`, or
`create` then `delete`). The threshold is zero for every resource type. Deploy run
40567560827 replaced `aws_ecr_lifecycle_policy` because an older gate allowed up to 10
deletes; `MAX_DESTROY` no longer raises that limit. A data source is ignored. An action of
`forget` (a removed block that leaves the object in AWS) is not a delete. A plan that is
missing, not valid JSON, or has a null or non-array `resource_changes` or `actions` aborts
too, including when the waiver below is set. The only waiver is a manual dispatch from
`main` while the `production` environment variable `DEPLOY_ALLOW_DESTROY` is exactly `true`.
Set that variable, dispatch **Deploy production**, then unset it. A `workflow_run` deploy
ignores the variable. The waiver applies only after the plan JSON parses, and the log lists
each destroyed or replaced address.

Deploy run 40583860493 planned a replace of
`module.audit_logging.aws_iam_service_linked_role.config` because that address was
tainted in remote state after the failed apply in 40567560827. Terraform replaces a
tainted resource, so the zero-delete gate stopped the deploy. After `terraform init`
and before either plan, the workflow runs `terraform state show` on that address
only. When the show output marks it tainted, the workflow runs `terraform untaint`
on that same address. If the address is missing from state, or it is present and
not tainted, the step does nothing and the run continues. The role `description`
is not ForceNew, so the configuration leaves it unset; `ignore_changes` on
`description`, `tags`, and `tags_all` keeps the following plan from calling
`iam:UpdateRole` or `iam:TagRole` on the service-linked role.

#### CloudWatch log groups

These log groups set `lifecycle { prevent_destroy = true }`:

| Resource | What it keeps |
| --- | --- |
| `module.jobs.aws_cloudwatch_log_group.job` | Per-job Lambda logs |
| `module.observability.aws_cloudwatch_log_group.lambda` | Pre-created function log groups |
| `module.api_keys.aws_cloudwatch_log_group.checker` | Key-rotation checker logs |
| `module.user_prefs.aws_cloudwatch_log_group.api_fn` | Preferences API logs |
| `module.user_prefs.aws_cloudwatch_log_group.api_access` | API Gateway access logs |

Terraform rejects the plan before it deletes retained events. That includes the empty-image
failure mode: `module.jobs` drops every job instance when `jobs_image_uri` is empty, and
`prevent_destroy` on the `for_each` log group rejects that plan. Changing retention is an
in-place update and stays allowed. Automatic KMS key-material rotation keeps the same key ARN
and stays allowed. Changing `name`, or the `for_each` key, is a replacement (destroy plus
create), so it is rejected too.

To rename or retire a log group on purpose, knowing that the replacement deletes its events:

1. Remove that resource's `prevent_destroy` block in a reviewed change. On a `for_each` log
   group the block covers every instance, so review the whole plan, not only the one key.
2. On the `production` environment, set the variable `DEPLOY_ALLOW_DESTROY` to `true`.
   Only an admin who can edit that environment can do this.
3. Dispatch **Deploy production** from `main`. The workflow still plans first and records
   the resources it will destroy. A run started by CI on `main` ignores the variable.
4. Unset `DEPLOY_ALLOW_DESTROY` (or set it to `false`) as soon as that dispatch has started.
5. Restore `prevent_destroy` in a follow-up if any of those log groups remain.

`prevent_destroy` is a literal in the configuration. It cannot be turned off from
`terraform.tfvars` or from `DEPLOY_ALLOW_DESTROY`. The variable only lets the destroy gate
accept a plan. Terraform still rejects the plan until the lifecycle block is removed.

#### Admin-only IAM on the deploy role

CI assumes `invdash-terraform-deploy` and is explicitly denied `iam:PutRolePolicy` on that role
(and on the OIDC provider / boundary). So changes to `module.github_deploy` — trust policy,
`iam-for-this-stack` (including the `iam:PassRole` / `iam:PassedToService` allowlist), boundary
attachments — **must be applied by an administrator** before CI can rely on them. The root
module in `infra/terraform` is the stack that manages this policy
(`module.github_deploy[0].aws_iam_role_policy.iam_for_stack`). The deploy workflow plans it
and `scripts/check-self-policy.sh` stops the apply. An administrator applies only that
resource, from `infra/terraform`, after `terraform init`:

```bash
terraform apply -target='module.github_deploy[0].aws_iam_role_policy.iam_for_stack'
```

That plan is an in-place update of the inline policy (0 to add, 1 to change, 0 to destroy).
Then rerun the deploy. The deploy role has no permissions boundary to update.

### What the deploy role may do

The workflow runs `terraform apply` for the whole stack, so the role is broad:

- **AWS managed `PowerUserAccess`:** every service except IAM, Organizations and Account. It covers
  S3, KMS, Lambda, ECR push, CloudFront, ACM certificates in us-east-1, Config, GuardDuty,
  Security Hub and the rest of the stack.
- **IAM limited to this project (inline `iam-for-this-stack`):**
  - read IAM;
  - create, update and delete `invdash-*` roles. Every role write that IAM's
    `iam:PermissionsBoundary` condition supports requires the role to carry
    `invdash-workload-boundary`: CreateRole, DeleteRole, UpdateRole, UpdateRoleDescription,
    UpdateAssumeRolePolicy, Put/DeleteRolePolicy, Attach/DetachRolePolicy and
    PutRolePermissionsBoundary. Only TagRole/UntagRole have no such key, and
    those actions stay on `invdash-*` roles. The Config service-linked role
    `AWSServiceRoleForConfig` is not in that set: it is imported and managed
    with a provider alias that has no `default_tags`, so the deploy role is
    not granted `iam:TagRole` on it;
  - attach only `AWS_ConfigRole` or `invdash-*` managed policies;
  - manage `invdash-*` managed policies, except the boundary itself;
  - pass `invdash-*` roles only to the services the stack uses (Lambda, Scheduler, Config, S3,
    EventBridge, GuardDuty malware protection, Synthetics);
  - pass exactly `arn:aws:iam::308639168050:role/aws-service-role/config.amazonaws.com/AWSServiceRoleForConfig`
    to `config.amazonaws.com` (`iam:PassRole` with `iam:PassedToService`). That role is not
    `invdash-*`, so the project-role statement does not cover it. Deploy run 40589041281
    failed `PutConfigurationRecorder` without this grant. The deploy role has no permissions
    boundary. `invdash-workload-boundary` is only on `invdash-*` roles and still allows
    `iam:PassRole` only for `invdash-jobs-scheduler` to `scheduler.amazonaws.com`;
  - create the DynamoDB Application Auto Scaling service-linked role
    (`AWSServiceRoleForApplicationAutoScaling_DynamoDBTable`) the first time the prefs
    table registers a scalable target. PowerUserAccess cannot create that role;
  - manage the account password policy.
- **Explicit denies:**
  - removing any permissions boundary;
  - changing or deleting the boundary policy;
  - any non-read action on the deploy role itself or the OIDC provider;
  - `sts:AssumeRole` into any role, including project roles and `OrganizationAccountAccessRole`
    in member accounts (this is the Organization management account);
  - all Identity Center and Identity Store actions (PowerUserAccess would otherwise allow creating
    users and account assignments).

**What the boundary enforces.** `invdash-workload-boundary` is a ceiling on every `invdash-*` role
the stack creates. It allows:

- service actions other than IAM, STS, Organizations, Account and Identity Center;
- the read-only identity calls the AWS Config recorder needs;
- only the prefs API's hop into `invdash-prefs-access`;
- `iam:PassRole` on `invdash-jobs-scheduler`, only to `scheduler.amazonaws.com`, so the
  release-day job (M1) can create its one-off schedules.

It explicitly denies:

- any change to the deploy role, the OIDC provider or the boundary;
- creating IAM users, access keys or login profiles;
- setting or removing permissions boundaries;
- assuming any other role.

So a role that CI creates or edits, even with an arbitrary inline policy, can't make IAM changes
when it's passed to Lambda. It can't change the deploy role, the provider or the boundary.

**Remaining risk, stated plainly:**

- **Broad non-IAM power.** CI and any bounded role it creates keep PowerUser-level rights over
  non-IAM services in this account: data in S3 and DynamoDB, KMS use, and turning off logging
  or Config. Someone who gets a malicious commit merged to `main` *and* gets a `production` run
  approved can do that much damage. They can't gain IAM, Organizations or Identity Center
  control through this role. Required reviewers and branch protection remain essential.
- **Boundary changes need an administrator.** CI can't change the boundary, the deploy role or the
  OIDC provider, so a pull request that changes any of them needs an administrator apply.
- **Unbounded legacy roles.** `iam:PassRole` can't be conditioned on a boundary. CI could pass an
  `invdash-*` role that exists without the boundary, but it can't create or edit such a role.
  After the first administrator apply, every Terraform-managed `invdash-*` role carries the
  boundary.
- **Narrower alternative:** a publish-only CI role (ECR push, site sync, CloudFront invalidation,
  `lambda:UpdateFunctionCode`), with every `terraform apply` run by an administrator.

**The role is named `invdash-terraform-deploy` on purpose:** the audit and config bucket policies
allow only this role and AdministratorAccess SSO roles to change their lifecycle rules.

The deployment performs a base Terraform apply only when the ECR repository is not yet in state,
builds/pushes an immutable arm64 image, applies the job Lambdas with that image, writes the
runtime configuration to an ignored `apps/web/config.json`, publishes the static site and
invalidates CloudFront. It then checks the site and generated configuration over HTTPS.
No application secrets are printed or shipped to the browser.

For infrastructure-only local changes, use the Terraform plan/apply flow above. Failed CI runs
stop deployment. A failed deployment reports a failed workflow; Terraform does not automatically
roll back. Fix the cause or revert the application commit and rerun the protected deployment.

## Initial five-year historical price load

The historical loader is independent of the regular daily refresh. It starts at the current
UTC date and requests half-open date ranges backwards in 90-calendar-day batches (defaults:
five years, five requests per invocation). Each ticker has a persisted cursor in
`curated/prices_daily/_backfill/state.json`. Each batch is upserted into the ticker's yearly
partitions (see [Price storage layout](#price-storage-layout)), so reruns replace the same rows
instead of duplicating records and never overwrite a `daily-prices` close for the same day. The
scheduled 15-minute invocation continues incomplete work; individual invocations are bounded to
avoid API timeouts.

After the image and `backfill` Lambda are deployed, start the initial load for the base tickers
and the index ETF proxies (`BASE_TICKERS` and `INDEX_PROXIES` in `services/data-jobs/src/app/universe.py`).
`trend_metrics` uses the ETF histories as drivers, so it needs them too:

```sh
aws lambda invoke \
  --function-name invdash-backfill \
  --cli-binary-format raw-in-base64-out \
  --payload '{"tickers":["TSLA","SPCX","SPY","DIA","QQQ","IWM","XLY","ITA","SMH"]}' \
  /tmp/backfill-result.json
cat /tmp/backfill-result.json
```

Replace `invdash` with the Terraform `project` value. The first run requests the newest available
window, then works backward. It is safe to invoke again: active tickers keep their current
cursor, and a completed ticker is not requeued. A scheduled run (every 15 minutes) reads the
watchlist, base tickers plus the capped prefs union, and queues any symbol that has no
checkpoint yet. A new watchlist ticker therefore starts within 15 minutes. A full five-year
load is about twenty 90-day batches, five per run, so about 60 to 90 minutes after it is
queued when Yahoo is not rate-limiting. Index ETF proxies are not on that watchlist unless a
user added them, so if you change `INDEX_PROXIES`, invoke the backfill with the new symbols.
The weekday `daily-prices` (D4) run collects the base tickers, user tickers and ETF proxies
going forward.

Monitor progress and failures:

```sh
aws s3 cp s3://<lake-bucket>/curated/prices_daily/_backfill/state.json -
aws logs tail /aws/lambda/invdash-backfill --follow
```

The state reports each ticker's cursor, batch count, rows stored and completion status. Logs
include requested/received/processed/rejected/stored counts, no-data boundaries and failed
tickers. CloudWatch custom metrics include requested days and backfill row counts. A failed
request leaves its cursor unchanged; the scheduled run retries it. Do not delete the checkpoint
to resume. Changing `backfill_years` while a load is active is rejected; use an explicit
`{"tickers":["TSLA","SPCX","SPY","DIA","QQQ","IWM","XLY","ITA","SMH"],"force":true}` event only when a deliberate full restart is intended.

The loader reports complete after reaching the five-year cutoff or an explicit provider
no-data boundary. It cannot guarantee five years for a newly listed or unsupported symbol.
Verify the earliest and latest `date` values in each ticker's yearly parquet objects and inspect
`complete`, `earliest_date`, `no_data_before`, and `failed_tickers` in the checkpoint.

## Price storage layout

Daily prices are stored as one Parquet object per ticker per calendar year:

```text
curated/prices_daily/ticker=<TICKER>/year=<YYYY>/prices.parquet
```

`daily-prices` (D4) and `backfill` write through `lake.upsert_prices`, which reads the
partition, merges the new rows, keeps one row per `(ticker, date)` and writes it back with an S3
conditional write (`If-Match` / `If-None-Match`), retrying if another job changed it in between.
When both sources have a day, the `daily-prices` row (`source_id` `DS-02`, Alpaca) wins over the
backfill row (`DS-05`, Yahoo). `dashboard-build` and `trend-metrics` read with `lake.read_prices`,
so a five-year ticker costs about six `GetObject` calls instead of one per trading day.

### Price columns and corporate actions

| Column | Meaning | Written by |
| --- | --- | --- |
| `close_raw` | Actual traded close; never re-adjusted | `daily-prices` (Alpaca `adjustment=raw`); `price-reconcile` derives it for backfill rows |
| `close` | Split-adjusted as of the last write or rebuild (Yahoo's `close`) | `daily-prices` (`adjustment=split`), `backfill`, `price-reconcile` |
| `adj_close` | Split- and dividend-adjusted as of the last write or rebuild (Yahoo's `adjclose`) | `daily-prices` (`adjustment=all`), `backfill`, `price-reconcile` |
| `volume` | Shares on the Volume lane | See [Daily volume source](#daily-volume-source) |
| `volume_source` | `DS-05` Yahoo consolidated, or `DS-02` Alpaca IEX | `daily-prices`, `backfill`, `price-reconcile` |
| `volume_iex` | Alpaca IEX share count. Null on Yahoo-only rows | `daily-prices`; kept after consolidated volume replaces `volume` |

Charts, 1-day returns and `trend-metrics` use `adj_close` (falling back to `close` on rows that
lack it); the dashboard shows `close_raw` (falling back to `close`) as the price. `daily-prices`
only re-adjusts its own 7-day window, so `price-reconcile` runs every weekday at 19:15 ET. For each
collected ticker it reads the last 35 days of Yahoo split/dividend events and rebuilds the
ticker's full history when it finds an event it has not seen that falls after the first stored
day, or when stored rows lack `close_raw`/`adj_close` (backfill rows and rows written before these
columns existed). A rebuild fetches Yahoo daily history from the first stored day, keeps the
`daily-prices` `close_raw`, recomputes `close` with the split ratios and `adj_close` with Yahoo's
dividend factor, and upserts every yearly partition of that ticker. Seen events are kept in
`curated/prices_daily/_reconcile/state.json` (`seen_events`, `last_rebuild`, `last_reason` per
ticker). A Yahoo failure for one ticker marks the run partial and is retried the next evening.
To force a rebuild of one ticker, remove its entry from the state file and invoke the job:

```sh
aws lambda invoke --function-name invdash-price-reconcile --payload '{}' /tmp/price-reconcile.json
```

### Daily volume source

Alpaca's free plan (DS-02, `feed=iex`) is IEX-only volume, about 2–3% of consolidated US volume. Yahoo daily history (DS-05) is consolidated volume. `daily-prices` used to store the IEX print in the same `volume` column the backfill had filled with Yahoo, so the series dropped about 40–90× on the day a D4 row replaced a backfill row.

`volume_source` records which print `volume` holds. `source_id` stays the price source (`DS-02` for `daily-prices` closes, `DS-05` for backfill) and is not the volume source. `volume_iex` keeps the IEX print after a consolidated value replaces `volume`.

| Writer | What it stores |
| --- | --- |
| `backfill` | Yahoo consolidated `volume`, `volume_source=DS-05`, `volume_iex` null |
| `daily-prices` | IEX `volume` and `volume_iex`, `volume_source=DS-02`. Closes stay on Alpaca |
| `price-reconcile` | For the last 10 NYSE sessions, replaces `volume` with Yahoo's consolidated volume when that session is in the chart it already fetched, and sets `volume_source=DS-05`. Does not add a Yahoo call. Older `volume` values are not rescaled. A missing `volume_source` is filled from `source_id` |

A session Yahoo does not return stays IEX and keeps `volume_source=DS-02`. Rows older than those 10 sessions that `daily-prices` already wrote stay IEX and stay marked `DS-02`; later runs do not walk back and rewrite them. `dashboard-build` copies `volume`, `volume_source`, and `volume_iex` onto each `price_history` bar. A traded close equal to the split-adjusted close, and an IEX print equal to `volume`, are omitted. `volume_source_changes` lists each date in that served series where the source differs from the previous bar (`from`, `to`). One source produces an empty list. The two prints are not scaled into each other. The dashboard series is the recent window used for first paint. The five-year series, with the same volume fields, is on `serving/chart_data/<T>.json`.

Limits: the Yahoo chart endpoint is unofficial and has no SLA, the same quota rules as backfill (#69). The steady-state reconcile reads volume from the 35-day event check; a split rebuild reads it from the full-history response that rebuild already requests. Hourly and intraday volume stay IEX-only. Between the 16:45 ET `daily-prices` run and the 19:15 ET reconcile, the newest bar is still IEX and the change date is served.

Deployments before this layout wrote one object per ticker-day
(`ticker=<T>/date=<D>/daily.parquet`) and one per backfill batch
(`ticker=<T>/batch_start=<D>/batch_end=<D>/prices_daily.parquet`). Readers still include and
dedupe those objects, so the new code is correct before and after compaction; compaction only
restores the read savings. To compact an existing lake once, after deploying this version and
with operator credentials (`s3:ListBucket`, `GetObject`, `PutObject`, `DeleteObject` on the lake
and the data KMS key):

```sh
cd services/data-jobs
pip install -r requirements-jobs.txt boto3
python scripts/compact_price_partitions.py --bucket <lake-bucket> --dry-run        # counts only
python scripts/compact_price_partitions.py --bucket <lake-bucket>                  # write yearly objects
python scripts/compact_price_partitions.py --bucket <lake-bucket> --delete-legacy  # verify, then delete legacy
```

The script is idempotent and deletes legacy objects only after confirming every legacy
`(ticker, date)` is present in the yearly objects. The lake bucket is versioned, so deleted
objects remain recoverable as noncurrent versions. Avoid running it at the same time as a
`backfill` or `daily-prices` run; conditional writes make that safe, but slower.

## Regular data refresh and manual runs

The default schedules are configured in `infra/terraform/variables.tf` and use
`America/New_York` in `infra/terraform/modules/jobs/main.tf`. Currently wired schedules include:

| Job | Schedule / trigger | Notes |
| --- | --- | --- |
| `daily-prices` | Weekdays 16:45 ET | Alpaca daily bars for base, user and index ETF proxy tickers (raw, split- and fully adjusted closes for the last 7 days). Volume on that write is IEX (`volume_source=DS-02`). NYSE weekends/holidays are skipped. |
| `q1-fundamentals` | Mondays 08:30 ET | Resolves SEC CIKs for base tickers and all stored watchlist tickers, then publishes quarterly series. A ticker added during the week waits for the next Monday. Q1 completion triggers dashboard/chart rebuilding. Non-filers and missing XBRL are explicit availability states. |
| `short-interest` | Weekdays 18:30 ET | FINRA only publishes on settlement cadence. A new equity waits for this run, which still pulls full history when that symbol is not in `history_complete`. |
| `options-daily` | Weekdays 16:50 ET | Enabled by default through `enable_options_daily`; uses the existing Alpaca indicative credentials. IV30 stays unavailable if the feed omits implied volatility. |
| `backfill` | Every 15 minutes | Queues watchlist symbols that have no checkpoint, then resumes persisted incomplete work. A new ticker starts on the next run, within 15 minutes. |
| `price-reconcile` | Weekdays 19:15 ET | Checks Yahoo for new splits/dividends and rewrites a ticker's adjusted history when needed. Replaces the last 10 sessions' volume with Yahoo consolidated volume when that session is present (job ID `RECONCILE`). |
| `macro-daily` | Weekdays 07:00 ET | FRED history/revisions, including the 11 constant-maturity Treasury tenors (`DGS1MO` through `DGS30`); federal holidays skipped. |
| `release-day` | Weekdays 06:35 ET and release-morning one-offs | Bootstraps the calendar and stores release history. D4, RECONCILE and non-idle BACKFILL events rebuild ticker links without provider calls. |
| `trend-metrics` | D1, D4, M1, RECONCILE and non-idle BACKFILL events | Publishes shared series metrics plus per-ticker correlation/effect history. |
| `regulatory-feeds` | Weekdays 06:25–22:25 ET | Form 4 insider rows, with share counts, for every watchlist ticker (capped at 25), plus the existing regulatory event feeds. A later submissions copy does not erase stored share counts. |
| `sec-filings` | Weekdays 06:00 ET | EDGAR filing metadata for every watchlist ticker. A new ticker waits for the next weekday morning. That run five-year-backfills at most two incomplete names. Others stay incremental. `no_sec_filer` and `failed` are explicit. |
| `dashboard-build` | Weekdays 07:45, 09:45, 11:45, 13:45, 15:45, 17:45, 19:45 and 21:45 ET, and only when a job event has marked the dashboard pending. Job Finished events inside 2 hours of the last publish do not publish | Publishes `serving/dashboard.json` and `serving/chart_data/<T>.json`, each with a gzip sibling, and records the dashboard document size. Recent filings come from `serving/filings/<T>.json`. The event rules remain; the handler drops the per-job burst. |
| `status-feed` | Any job-finished event | Publishes `serving/status.json`. |
| `kalshi-fomc` | Not scheduled | Collector and status-feed id `KALSHI` exist. Live fetches stay off until the Kalshi terms are accepted. No next run is advertised. |

### Serving encoding and size limits

CloudFront compresses the static site (`index.html`, `app.js`, `styles.css`). It does not compress the API. `GET /dashboard`, `GET /chart/{ticker}` and `GET /status` come from the HTTP API and the prefs Lambda. HTTP APIs have no built-in response compression.

When the request `Accept-Encoding` includes `gzip` (q greater than zero) and the JSON body is larger than 1 KB, the Lambda returns that body gzip-compressed (level 6) with `Content-Encoding: gzip`, `Vary: Accept-Encoding` and `isBase64Encoded: true`. Clients that do not accept gzip, and bodies of 1 KB or smaller, still get plain JSON. The existing `Content-Type`, `Cache-Control: no-store`, `X-Content-Type-Options` and `Strict-Transport-Security` headers are unchanged. API Gateway CORS is unchanged. Browsers send `Accept-Encoding: gzip` and `fetch` decompresses the body, so the web app does not decode gzip itself.

`dashboard_build` writes `serving/dashboard.json.gz` and `serving/chart_data/<T>.json.gz` next to the plain files (gzip level 6, timestamp omitted). The API returns those bytes when they decompress to the document it is about to send, and it caches gzip bytes in the warm Lambda keyed by S3 ETag. `/dashboard` also inlines the latest `serving/status.json`, so its cache key includes that object's ETag. If the inlined status changes the bytes, the precompressed dashboard object is not used and the assembled JSON is compressed instead. `/status` is compressed in the Lambda when it is over 1 KB; the status feed does not write a sibling.

The synchronous Lambda response limit is 6 MiB (6,291,456 bytes), measured on the proxy JSON. A gzip body counts in its base64 form, about a third larger than the bytes on the wire. If that payload would exceed the limit, the route returns HTTP 503 `RESPONSE_TOO_LARGE` instead of a truncated 500 or 502. `dashboard_build` emits `DashboardRawBytes` and `DashboardGzipBytes` in the `InvestorDashboard` namespace with the same `service` dimension as the other job metrics. Alarm `invdash-dashboard-payload-size` fires when the maximum raw dashboard document in a six-hour window is over 4 MiB (4,194,304 bytes). That threshold is unchanged. `dashboard.json` keeps the summary needed for first paint, including the last 64 daily closes per ticker. Five-year price history, short-interest history, and correlation series are on `serving/chart_data/<T>.json`, which the page loads when a ticker or market overlay is selected. A synthetic 25-ticker build must stay under 2 MB raw.

### Header market status

`dashboard_build` adds `market` to `serving/dashboard.json` from the same NYSE holiday calendar the hourly collector uses. Regular hours are 09:30–16:00 ET. Early-close days end at 13:00 ET (July 3 when July 4 is a weekday, the Friday after Thanksgiving, and December 24, unless that day is itself a full holiday). Weekends and NYSE holidays are `closed`. Before the open on a session day the status is `pre`; after the close it is `post`. This is computed while the snapshot is built. There is no extra schedule and no Terraform change.

The page keeps a one-minute timer, and it also wakes at `next_open` or `next_close`, and writes the new words into the existing badge. It does not rebuild the dashboard. Whether the calendar should instead live only in the browser is still an open question.

### Rates and yields sources

The Rates & yields drawer reads one shared `rates` object on `serving/dashboard.json`. It is not per ticker. Missing blocks stay null. They are not filled with zeros or design samples.

| Block | Source | Schedule | Notes |
| --- | --- | --- | --- |
| `rates.curve` | FRED constant-maturity `DGS1MO`, `DGS3MO`, `DGS6MO`, `DGS1`, `DGS2`, `DGS3`, `DGS5`, `DGS7`, `DGS10`, `DGS20`, `DGS30` | Weekdays 07:00 ET with D1 | Today's yield, the print on or before 30 calendar days earlier, and the change in basis points. The regime label needs both the 2Y and 10Y moves. Tenors that are not already trend drivers are stored in the same macro table and are not chart overlays. |
| `rates.fomc` | Kalshi public market-data API (DS-89), no key | Not enabled | The collector parses the next meeting's cut, hold and hike prices, stops on 4xx and 429 without retry, and has status-feed id `KALSHI`. Live fetches stay off until Ram accepts the Kalshi terms. Until a document is stored, the panel says Kalshi is unavailable. |
| `rates.policy_path` | Not selected | No job | Ram has not chosen the Atlanta Fed market probability tracker, Kalshi multi-meeting markets, or fed funds futures. The field is null. The panel heading says Atlanta Fed and the body says the source has not been selected. |

The drawer body is the curve (regime, 2Y/10Y one-month note, filled area, tenor changes), then FOMC, then the policy path. It does not repeat the 2Y, 10Y, 30Y, spread, real, SOFR, or breakeven sparkline rows. `releases.inflation` on the same document holds the last six CPI YoY prints (`CUSR0000SA0`) and the headline and core direction from the last two prints. Each print's change is versus the previous YoY print, not a Cleveland Fed nowcast. Nowcasts and Kalshi CPI probabilities are not stored, so the inflation panel says the nowcast is absent.

D1, M1, TREND and DASHBOARD use conditional S3 leases to prevent concurrent
read/build/publish runs from overwriting newer documents. Leases expire after 15
minutes (longer than these functions' maximum ten-minute timeout); contending
invocations fail explicitly and use Lambda retries/DLQ handling, not success-shaped
skips. If retries exhaust, replay the affected DLQ event after the current run ends.
Do not manually clear an unexpired lease while its function is running.
Rejected EventBridge job-finished publishes also fail successful jobs for retry.
Partial status includes safe failed source IDs; a holiday/no-new-print skip is not
a successful new observation. See [trend serving](trend-serving.md) for warm-up
thresholds and live verification.

FINRA short-interest percentages use SEC `EntityPublicFloat` when the public-float
market-value fact and its measurement-date close are available. The estimated share
count is that USD value divided by the split-adjusted daily close; it is not a directly
reported float-share count. The estimate applies only to settlement dates on or after
the filing date. Before that, or when the matching price is unavailable, the chart uses
SEC shares outstanding and labels it as a proxy.

Use a one-off Lambda invocation for manual refreshes, for example:

```sh
aws lambda invoke --function-name invdash-daily-prices --payload '{}' /tmp/daily-prices.json
```

To change schedules, update the relevant job entry in `infra/terraform/variables.tf`, inspect
`terraform plan`, then apply. Do not create a second schedule manually for the same job.
Check `/status` in the signed-in dashboard or `serving/status.json` for the latest run and
failure state. The `/dashboard` and `/status` API routes require a Cognito access token.

### Dashboard panels, catalysts and sentiment

The #27 roadmap UI consumes the existing schema-v3 serving document and chart histories:

- Signals rank finite driver effects, show price/macro regime labels and report release
  sensitivity only with a finite correlation and at least 12 paired releases. Sensitivity
  is historical association, not a causal forecast.
- Market comparison rows follow the chart's selected index overlays and the
  active period. Return and relative performance use adjusted closes. ρ and β
  are the last 90 paired daily returns (at least 20), stored on the ticker's
  chart file, not on `dashboard.json`. Correlation drift lists the live daily
  drivers from the design (yields, real yield, VIX, dollar, WTI, policy
  uncertainty) and flags a 30D versus 90D shift of at least 0.08, or a sign
  change. The sparkline is up to six months of 30D correlation.
- Moving averages require
  all 10/20/50/100/200 observations; missing history is never replaced with demo series.
  Rates, inflation, volatility, dollar/oil and policy panels identify missing inputs.
  Policy uncertainty is a proxy, not a tariff-rate or geopolitical-risk measurement.
- Catalysts combine scoped `events` (`event_ts`, `type`, `title`, `source_url`, `tickers`),
  ticker filings (`filed_at`, `form`, `title`, `url`), upcoming `releases.next`
  (`series`, `release_ts`) and stored release dates. Category filters control chart markers.
  Distinct filing URLs are preserved even when titles/dates match. Nontrading-day events
  align to the next stored session; intraday events use the first stored bar on that date.
  Calendar rows outside the selected period cannot focus a marker. Recent catalyst rows
  show the same aligned session's 1-day move from adjusted closes (`close[i] / close[i-1] - 1`),
  or "—" when that close is missing. An after-close print on a trading day still uses that
  day's session; Ram has not decided whether it should use the next session. The feed is bounded
  published history, not an exhaustive corporate calendar.
- `news.sentiment_history` contains up to 90 observed `{date, value}` points. Each value
  averages the selected ticker's finite daily `mean_sentiment` over seven calendar days;
  missing days are not fabricated, future/invalid dates are excluded, and duplicate dates
  use the last valid row. H2 already publishes `ticker`, `date`, `mean_sentiment`,
  `weighted_sentiment`, `articles`, `bullish` and `bearish` in `curated/news_daily/`.
  The panel and `NEWS:SENTIMENT` overlay use this history, not other tickers' scores.
  Sentiment overlays match observed dates exactly rather than carrying an old score
  into unobserved sessions; the legend identifies the last observed date in the window.
  The existing five-overlay cap and explicit preference-save errors remain unchanged.
- Tesla shows reported deliveries/FSD subscribers only when quarterly facts exist.
  Robotaxi fleet counts, state permit counts and regional FSD approval counts have no
  structured live feed. SpaceX shows curated launch events and existing government awards;
  active-satellite counts and a measured launch-cadence series are also unavailable.
  Neither panel treats design sample values as live facts. Fundamentals remain chart
  overlays; the removed bottom table and above-chart summary cards are not restored.
- All-driver, correlation, catalyst and methodology drawers retain their open state
  during redraws without changing ticker, period or overlays. Driver sorting is local
  session state. The header data-time button opens collection schedules; its separate
  refresh button still reloads serving documents, not provider jobs.
- Detail cards use the same `display.panels` string map as the drawers. A third value,
  `dismissed`, hides a card until Hidden panels restores it to `open`. `display.panel_mode`
  is `follow` (the default when the key is missing) or `all`. Ram has not confirmed the
  default, and has not decided whether adding an overlay should reopen a dismissed card.
  This build does not reopen it. Follow mode shows Market comparison, Moving averages,
  Rates & yields, Inflation surprise, Volatility, Dollar & oil, Tariffs &
  geopolitics, the company panel and News & sentiment only when that overlay group is
  active. Risk covers both Volatility and Dollar & oil. Correlation drift has no group,
  so it stays visible in Follow mode until dismissed. A PUT that omits `panels` or
  `panel_mode` keeps the stored value.

Local roadmap captures use captured live market/news data with mock authentication and
preferences; they do not verify a production Cognito sign-in or deployment.

## Build, run and verify the web application

For local UI work, create a local runtime config based on `apps/web/config.example.json` or
generate it from deployed Terraform outputs:

```sh
terraform -chdir=infra/terraform output -json site_runtime_config > apps/web/config.json
python3 -m http.server 8080 --directory apps/web
```

Ensure `http://localhost:8080/` is in the Cognito callback/logout and API CORS settings for local
development. The root callback is compatible with Python's basic static server. Production uses
`/auth/callback` on `public_url` (the custom domain when `site_domain` is set, otherwise the
CloudFront URL) and its SPA fallback. Cognito still allows the CloudFront callback and logout
URLs. The plain CloudFront hostname is not redirected. Open `http://localhost:8080/` and sign in
with an invited Cognito user (MFA is currently off). The application keeps the access token in
memory and the refresh token in `localStorage` for this origin only. A reload or a new tab stays
signed in until that refresh token expires, is revoked, or the user signs out.
`investor.vellamsetti.com` and the CloudFront hostname do not share a session. It uses PKCE,
renews the access token with a silent refresh, and sends access tokens only as Bearer
authorization headers. Tokens are not put in URLs, cookies, or logs. `config.json` is git-ignored.

For deployment, use the protected Actions workflow or publish the generated config and site
using the S3 bucket and CloudFront distribution in the `site` output. Verify the home page,
`/config.json`, sign-in, `/prefs`, `/dashboard` and `/status`.

## Users, monitoring and rollback

Create invite-only Cognito users with the pool ID from `terraform output -json cognito`.
The pool uses email as the username and recovers accounts only through a verified email.
Pass `--region us-west-1`; an AWS CLI profile often defaults to `us-east-1`, which is not
this pool. Set both `email` and `email_verified=true`. Without a verified email, Forgot
password does not send a recovery code, and a lost temporary password needs an administrator
reset.

```sh
aws cognito-idp admin-create-user \
  --region us-west-1 \
  --user-pool-id <user-pool-id> \
  --username <email> \
  --user-attributes Name=email,Value=<email> Name=email_verified,Value=true \
  --desired-delivery-mediums EMAIL
```

Require the invited user to complete the temporary-password setup. Company-metric approval uses the `admin` Cognito group, which Terraform creates with no members. Do not add the public demo account `ram.vellamsetti@gmail.com`. Add your own account with:

```sh
aws cognito-idp admin-add-user-to-group --user-pool-id <user-pool-id> --username <your-email> --group-name admin
```

Cognito MFA is **off** (password-only sign-in) by design for now; Plus-tier threat protection stays enforced. Never
disable the JWT authorizer to troubleshoot a browser sign-in issue.

This is separate from **AWS console / IAM Identity Center MFA**, which remains required. Alerting
on console MFA changes (for example `DeactivateMFADevice`) is unchanged.

Use CloudWatch dashboards, alarms and the SNS ops topic from Terraform outputs to review Lambda
errors/throttles, API 5xx responses, prefs-table read/write throttles, data freshness/job status,
dead-letter messages, CloudFront errors and deployment health. The audit bucket (CloudTrail) and
the config bucket (AWS Config history) retain infrastructure events.
CloudFront hosting and the API are monitored; the Synthetics freshness canary remains off until
the pipeline exposes a deliberately public, non-sensitive health document.

For application rollback, revert to a known-good commit and rerun the protected deployment. For
a manual S3-site rollback, use S3 object versions to restore the previous `index.html`, CSS,
JavaScript and config, then invalidate CloudFront. For a Lambda image rollback, set
`jobs_image_uri` to a previously published immutable ECR tag and apply Terraform. Do not delete
Terraform state or the data-lake checkpoint during rollback.

## Dashboard themes and Cognito branding

Account settings -> Theme & display offers six application themes. The `display.theme`
preference is validated by the preferences API, defaults to `industrial-dark` for legacy
accounts, and is saved alongside the existing display/chart settings. Direction colors remain
independent: **Theme default** uses the theme's up/down colors; the other palettes override
direction only. Failed saves roll back through the existing settings error/retry flow.

Production themes reuse the palettes in `docs/design-roadmap/themes/themes.json`.
`apps/web/theme.test.js` verifies their correspondence and measures contrast on page, panel,
raised, hover, selected, and direction-badge backgrounds. Runtime colors are adjusted toward
black/white where needed; design screenshot contrast alone is not a production guarantee.
Categorical overlays keep stable identities and adapt for chart-background contrast; they do
not use semantic up/down overrides. No authentication material is stored for theme persistence.

Cognito is on a separate origin, so application CSS and per-user themes cannot style its pages.
Terraform supports both branded classic login and Managed Login v2:

| Configuration | Effect |
| --- | --- |
| `cognito_login_branding_version = 1` (default) | Match the default Industrial Dark brand with Cognito's supported classic CSS selectors. Keep the existing login experience; classic cannot reproduce arbitrary layout/typography. |
| `cognito_login_branding_version = 2` | Create/manage a dark Managed Login style for the existing web client, including page/form/input/button/link/focus styling. Requires Essentials or Plus. |
| `cognito_allow_branding_migration = true` | Explicitly authorize deployment to change an existing domain's branding version after preflight. Normally leave this `false`. |

The deployment preflight reads the actual domain version and pool tier using its AWS identity
and refuses an unapproved version change. Local AWS access was unavailable during development:
do not infer the deployed branding version from the Terraform source. The default keeps
classic branding until the Managed Login migration has been checked. These settings do not
change PKCE, callbacks, scopes, passwords, MFA, token lifetimes, or invite-only behavior.

### Managed Login migration and rollback

1. With authenticated AWS access, run `terraform output -json cognito` to obtain the pool/client
   IDs and domain. Describe the domain with `aws cognito-idp describe-user-pool-domain` and
   describe the pool/client. Save the current branding configuration privately for rollback.
   Confirm the pool tier supports Managed Login and the current web client/callbacks are correct.
2. Check for an existing style with `aws cognito-idp describe-managed-login-branding-by-client`.
   A ResourceNotFound response means there is no style; other errors must be resolved, not
   treated as absence. If a style already exists, import it rather than creating a duplicate:
   `terraform import 'module.site_auth.aws_cognito_managed_login_branding.web[0]' '<pool-id>,<branding-id>'`
   after configuring version 2. Likewise import an existing classic customization if it was
   previously managed outside Terraform. Do not delete an existing style merely to change it.
3. Set `cognito_login_branding_version = 2` and `cognito_allow_branding_migration = true` in the
   production tfvars (including the deployment's `TERRAFORM_TFVARS` secret). Review a Terraform
   plan: pool/client replacement or authentication-policy changes are not acceptable.
4. Schedule a controlled rollout. AWS requires the domain for the branding resource, so the
   domain update precedes creation of a new style. Login might be briefly unavailable until
   the style is assigned. Keep the prior configuration available and do not treat the domain
   version change alone as success. A failed style creation requires recovery/rollback.
5. Verify the real login, first-login password change, password reset, error prompts, callback,
   and logout; verify any code/MFA prompts already enabled in this pool. Verify mobile and
   keyboard use. Do not enable a new factor just to test branding.
6. Set `cognito_allow_branding_migration = false` again after a successful rollout.

To roll back v2 to the previously verified classic experience, set version 1 and temporarily
authorize the migration, review/apply the plan, and verify classic login. Terraform restores the
matching classic CSS and removes its managed style. Then disable migration authorization again.
Never delete/recreate the user pool/client or reset client settings as a branding workaround.
For an application-theme rollback, revert the application change and deploy a known-good commit;
stored theme IDs are non-sensitive preferences, not authentication state.

AWS references: [Managed Login branding](https://docs.aws.amazon.com/cognito/latest/developerguide/managed-login-brandingeditor.html)
and [classic customization limitations](https://docs.aws.amazon.com/cognito/latest/developerguide/hosted-ui-classic-branding.html).

## Troubleshooting

| Symptom | Checks and recovery |
| --- | --- |
| Backfill has not advanced | Inspect checkpoint and Lambda logs; check Yahoo status/rate limits and function timeout. Retry the same event; keep state. |
| API rate limiting / throttles | Review `429`, `Retry-After`, retry logs and per-provider schedules. Reduce batch/work-per-run settings or space runs; do not raise concurrency blindly. |
| Missing or stale prices | Check D4 Lambda state, Alpaca SSM credentials, schedule timezone, source failures and the S3 `ticker=<T>/year=<YYYY>` partitions; then run the collector manually. |
| Dashboard API returns 503 | `DASHBOARD_NOT_READY`: the build has not published `serving/dashboard.json`. Check build permissions/logs, upstream events and S3 serving keys. `RESPONSE_TOO_LARGE`: the document would exceed the 6 MiB Lambda response limit. Check `DashboardRawBytes` and alarm `invdash-dashboard-payload-size` (raw over 4 MiB). |
| Preferences API returns 409 | Another tab updated the version; reload `/prefs` and retry. A 401 means sign-in expired; sign in again. |
| API returns 5xx | Review API Gateway access logs and `invdash-prefs-api` Lambda logs; verify scoped DynamoDB role, KMS decrypt and S3 read permissions. |
| Site does not load or sign-in loops | Check `config.json`, callback/logout URLs, CORS origin, Cognito domain/client, CloudFront status and browser network errors. Invalidate after config changes. |
| Custom domain 301s to `http://*.cloudfront.net/auth/callback` | GoDaddy URL forwarding is still on. Remove it and add the CNAME in [Custom domain](#custom-domain). |
| Sign-in `redirect_mismatch` on the custom domain | Cognito must allow `https://investor.vellamsetti.com/auth/callback` and logout `https://investor.vellamsetti.com/`. Re-apply with `site_domain` set. |
| Browser CORS error on the custom domain | `site_origins` includes `https://investor.vellamsetti.com` only when `site_domain` is set. Re-apply, then confirm the preflight `Access-Control-Allow-Origin`. |
| Collector fails or goes to DLQ | Inspect structured Lambda logs and `failed_sources`, verify SSM credentials and allowlisted host, fix the root cause, then manually replay an idempotent event. |
| Database/DynamoDB failure | Check table status, provisioned capacity, KMS key state, API Lambda role assumptions, and the site API alarm `invdash-site-api-5xx`. Preferences use point-in-time recovery. The read and write throttle alarms were removed (#354). |
| Infrastructure apply fails | Read the first Terraform error, inspect state lock and AWS service quotas, then rerun `terraform plan`; do not force-unlock unless the lock owner is confirmed stopped. |
| CI/CD fails | Start with the failed job logs. A failed check never deploys. For an AWS failure verify the production environment approval, OIDC subject trust, role permissions, tfvars/backend config and ECR/site outputs. |

## Preferences table cost

`invdash-user-prefs` is the only DynamoDB table in this stack (us-west-1). It uses provisioned
capacity so reads and writes stay inside the always-free DynamoDB allowance: 25 GB of storage,
25 read capacity units, and 25 write capacity units per account per Region. On-demand
(`PAY_PER_REQUEST`) requests are billed from the first request and do not use that allowance.

Steady capacity is 5 RCU and 5 WCU. Application Auto Scaling may raise either dimension while
utilization stays above 70%, and it will not go above 25 or below 5. Those maxima are the whole
Regional free-tier ceiling. Another DynamoDB table in this account and Region would have to share
them. A settings save or a chart watchlist check is one item under 4 KB (1 WCU or 1 RCU).

Billing mode can change only once per 24 hours. Apply in a quiet window. The update is in place: same table, no
data copy. If a plan shows capacity moving back to 5 while the table is scaled up, wait until it
scales in. Terraform sets the 5/5 baseline; auto scaling owns the burst. Terraform does not ignore
later capacity drift, because ignoring it on this switch would seed 1 capacity unit instead of 5.

Charges that are not covered by the capacity free tier:

* **Point-in-time recovery** stays on (CP-9, CP-10). It is billed per GB-month (about $0.20/GB-month
  in us-west-1) and is not in the free tier. The table is well under 1 MB, so this line is a
  fraction of a cent. Deletion protection stays on and has no charge.
* **Customer-managed KMS.** The data key is shared with the data lake. The key itself is about
  $1/month, plus requests above the 20,000 free requests per month. That charge is not specific
  to this table.
* **Application Auto Scaling alarms.** The read and write target-tracking policies keep their
  eight CloudWatch alarms. Those alarms are outside Terraform (#354) and remain until the table
  moves off autoscaling. The separate throttle alarms `invdash-user-prefs-read-throttle` and
  `invdash-user-prefs-write-throttle` were removed in that issue.

## Known gaps and assumptions

* The full source catalog and all documented collection frequencies have not been implemented.
  Existing job-map entries and status-feed job names are not evidence that collectors exist.
  The implied policy path source is undecided, so `rates.policy_path` is not served. The Kalshi
  FOMC collector is implemented and not enabled: status-feed id `KALSHI` has no schedule until
  the terms are accepted.
* The historical price loader does not backfill macro or news. A new watchlist ticker is
  picked up on the next scheduled run: price history within 15 minutes, SEC filings at the
  next weekday 06:00 ET (at most two incomplete five-year pulls that morning), fund filings
  at the next weekday 07:00 ET, short interest at the next weekday 18:30 ET, and quarterly
  fundamentals on Monday 08:30 ET. Saving a watchlist does not start those Parquet collectors.
* Fundamentals infer fiscal quarters from the annual duration fact's end month, using the
  fiscal-year end year as the label. Changing fiscal calendars and 52/53-week years crossing
  month boundaries still require a reviewed fiscal-calendar mapping. Public float is a sparse,
  usually annual USD series. Deliveries and FSD subscribers stay reviewed manual observations until the matching company-metrics catalog entries are approved, and a missing manual file is logged.
* The watchlist limit is 25 per user (separate from the existing 25-ticker cross-user collector
  cap). Legacy over-limit lists are never trimmed: display/chart/pin/reorder/removal saves work,
  but new symbols are blocked until capacity is available. Each chip draws that ticker's last
  22 adjusted closes (the 1M window) with the shared sparkline helper. Ram has not decided
  whether the window should follow the selected chart period, whether chips should show a
  short company name, or whether phones should hide the line. The name is not in the snapshot,
  so it is not shown. Phones keep a smaller line.
* Fundamentals are chart overlays, not a separate bottom table. The snapshot's existing
  fundamentals array is retained for compatibility. Seven metrics remain supported; #76
  supersedes #71's always-visible unavailable chips. Overlay chips/groups and lane toggles
  appear only when their aligned series has a finite value in the selected ticker/period.
  Pre-window macro/fundamental/FINRA/options values retain existing carry-forward behavior,
  moving averages use prior daily history, and sentiment uses observed dates only.
* The chart order is overview, overlay tabs with pinned **Clear all**, active-group chips,
  the price chart, selected data-bearing lanes (**Volume, Short interest, Macro pressure,
  Options**), the shared time axis, the legend, lane controls with **Hide all**, then
  in-window catalyst categories with **Clear all**. Volume stays directly under the price
  chart. Ram has not answered #84 question 3, so the legend is not moved above the chart
  or below the lane toggles. The legend names the price line and each visible overlay
  with a line key whose dash matches the plot. The adjusted range is the price key's
  tooltip. Averages say how far price is above or below. Market series show the percent
  change from the period start. Macro series say own scale, inverted when the plot
  flips them, and the 90-day correlation from the trend row when that row has one,
  otherwise the latest finite correlation history point. Lane display order never
  rewrites saved selection order.
  Loading/error states preserve known chart-backed controls without drawing stale values;
  the existing historical-data error and Refresh data retry remain visible.
* Hidden saved choices remain in preferences and reappear when data returns. Adding above
  the unchanged five-overlay cap evicts hidden choices before the oldest visible choice.
  Overlay Clear all also clears hidden choices; Hide all persists an empty lane array.
  Both actions affect only the selected ticker. Catalyst Clear all remains session-only;
  choosing a calendar event re-enables its category. Large Fundamentals groups have no
  bulk-add button, and Market bulk-add selects at most five.
* The signed-in header reads **Signed In**, with the refresh summary on a second line
  (`N jobs ok`, plus `M need attention` when collectors are partial or failed). The words
  are the status cue; color follows the same tone. Its accessible name includes the account
  and that summary. The menu is still named Account and the settings dialog Account settings.
  The label and the job line stay hidden at phone widths, where the account icon and its
  dot remain. **Private workspace** is in the account menu. Ram has not decided whether
  those words should stay.
* The header market badge reads the `market` block on `serving/dashboard.json` (`open`,
  `closed`, `pre`, `post`, plus `next_open`, `next_close`, and `as_of`). The browser
  formats the next open or close in the signed-in time zone and updates that text when
  the clock crosses a boundary, without redrawing the page. A missing block says the
  status is unavailable. Ram has not decided whether this stays a served block or moves
  to a browser-only calendar; the second calendar was not added. It is not a new job.
* Overlay colors use the active theme's six series tokens. Extra stable slots blend adjacent
  series tokens in 13% increments per cycle and retain at least 3:1 chart contrast. Shadows
  and the settings backdrop use light/dark theme tokens.
* Deployment-review notifications remain GitHub environment notifications. Ops and security
  email, including ram.vellamsetti@gmail.com, and optional SMS are sent by `invdash-alert-notifier`.
  Each issue sends at most `email_max_per_window` emails per fixed Pacific clock window
  (`email_window_minutes`, default 60) and, when `alert_sms_e164` is set, at most
  `sms_max_per_window` texts per its own window (`sms_window_minutes`, default 60). Both
  defaults are one clock hour aligned to local midnight (14:00-14:59 Pacific), not a rolling
  hour from the first send. The channels are counted separately. Set the four values in
  Terraform (`email_window_minutes`, `email_max_per_window`, `sms_window_minutes`,
  `sms_max_per_window`). Repeats in the window are not mailed or texted; the log line records
  the issue key, the channel, and the suppressed count. The next window's first message for
  that channel includes the count. If the dedupe table errors, that channel still sends.
  Confirm the invdash-ops-alerts and invdash-security-alerts subscriptions. On October 8, 2026 the account was
  in the SMS sandbox with no sending number. Do not subscribe the inbox or the phone directly
  to the intake (-alarms) or CloudFront topics; that bypasses the cap. AWS Budgets mail is not
  part of this cap. Vulnerability findings are keyed by CVE (or GHSA) id plus the affected ECR repository or Lambda function, not by the reporting product, so an Inspector finding and its Security Hub copy are one issue and mail once. Those keys use `vuln_window_minutes` (default 1440, one Pacific calendar day aligned to midnight) on both channels, so rescans and new image pushes with the same CVE do not re-send it every hour. Other security findings (GuardDuty, Security Hub controls, Inspector network findings) keep their product-specific keys and the normal windows.
* The UI is a zero-build vanilla JavaScript implementation rather than the architecture
  document's proposed TypeScript/Vite/Svelte stack.
* No public freshness document is currently published, so the external Synthetics canary is
  intentionally disabled. Do not point it at authenticated user data.
* The GitHub deployment role, OIDC provider, remote state bucket and protected `production`
  environment must be configured by the account/repository owner before the automated
  deployment workflow can run.
* Live AWS provisioning, external-provider behavior and browser-device testing cannot be
  confirmed without the corresponding credentials, AWS account and browser/runtime tooling.
