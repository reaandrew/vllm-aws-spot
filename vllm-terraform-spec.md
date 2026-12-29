# Build spec for Claude Code — self-hosted models with vLLM on AWS Spot with Terraform

**Target** — Keep a personal vLLM endpoint in Paris (`eu-west-3`) near **USD 35 per calendar month**. Start one `g6.xlarge` Spot worker at **09:00 Europe/London, Monday to Friday**. Scale to zero after **30 continuous minutes without inference**. Send spend alerts by email. The operator can change the schedule and start a session on demand.

**Important defaults** — A fresh deployment starts at zero. A scheduled start requests capacity at 09:00, so the endpoint becomes available after the cold start. It will not stay up all day without use. Idle shutdown never triggers a same-day restart by itself. The default plan has no load balancer or NAT gateway. AWS Budgets checks the whole billing account by default. Use the project filter in section 5.2 for a shared account.

## 1. Instructions to Claude Code

Implement this spec in the current repository. It is self-contained. No prior conversation, archive or AWS deployment is required.

1. Inspect the repository and any `CLAUDE.md` that applies, including the user's global one. Reuse compatible code, preserve unrelated work and state any assumptions. If the repository is empty, use the layout below.
2. Implement all AWS infrastructure in **native Terraform HCL** with the HashiCorp AWS provider. Do not generate CloudFormation, CDK, SAM, Pulumi or wrappers around an existing stack. Keep AWS CLI usage to preflight, diagnostics and runtime access.
3. Build the infrastructure, cost controller, host activity monitor, operator client, offline tests and runbook. Run the local checks in section 10, fix failures and provide the results. Do not stop at a design or leave implementation placeholders.
4. This handoff authorises local implementation and tests. Run account-specific checks or deploy billable resources only when the operator requests that work. Keep the deployment, rotation and destruction steps explicit and separate. Never silently adopt, replace or delete pre-existing infrastructure.
5. Report the paths changed, checks run, remaining prerequisites and exact next commands. Distinguish verified local results from live AWS or GPU results. Never report that the model is running solely because Terraform finished.
6. Work through the build in this order, running the relevant section 10 checks after each stage: Terraform core (sections 3, 4, 5, 6 and 7), controller and activity monitor (5.1), budget (5.2), optional HTTPS (8), then client and runbook (9). Track the stages as tasks. This spec is long, so reread the relevant section before starting each stage instead of relying on memory.
7. Commit or push only when the operator asks. Run `lefthook run pre-commit` before any commit, use conventional commit messages and never pass `--no-verify`.

**Precedence over `CLAUDE.md`.** The global security, testing and credential rules always apply. For this project only, this spec replaces these global defaults:

| Global default | This project |
| --- | --- |
| `terraform/` and `aws-setup/` | One root, `infra/` |
| Go Lambdas | Python Lambda and scripts, tested with `unittest` |
| Frontend, BFF, API Gateway, custom domains, preview environments | Not used |
| GitHub Actions deploy workflow and semantic release | Not used. Deployment is manual, as described in section 9. |
| Bedrock models | Not used. The model runs on vLLM. |

**Scope.** Serve one configurable, public, ungated Hugging Face text model at a time through vLLM's OpenAI-compatible API. The default is Mistral AI's European, Apache-2.0-licensed `mistralai/Ministral-3-8B-Instruct-2512` checkpoint. Changing the model must need only variable changes, with no code edits. Support streamed and ordinary chat. Keep inference on the worker. Exclude private or gated weights, multi-GPU or multi-host models, training, Unsloth, multimodal inputs, external inference APIs, Kubernetes, a custom inference proxy, and a web UI from this build.

**Requirement added 29 December 2026: AI guardrails.** Keep the AI guard models. If they need a GPU, run them on the worker and use a larger instance instead of dropping them. This replaces "one text model at a time" for guard models only, and the instance limits in section 4 where they conflict. The decision and the resulting setup are recorded in `EXPERIMENT.md`.

## 2. Architecture and availability

```mermaid
flowchart TD
    User["Trusted operator"] --> Tunnel["IAM-authorised SSM tunnel"]
    App["Optional application"] --> ALB["HTTPS ALB with one allowed client IP"]
    Tunnel -->|Host port 8000| Worker
    ALB -->|HTTP 8000| Worker
    subgraph Fleet["EC2 Spot Auto Scaling group across two eligible zones"]
        Worker["G6 worker with one L4"] --> Server["vLLM serving the configured model"]
    end
    ECS["ECS daemon service"] -.->|One task per worker| Server
    Secret["Secrets Manager"] -.->|API key at startup| Server
    Server -.-> Logs["CloudWatch Logs"]
```

The diagram shows one worker. ECS schedules containers. Requests go directly to the published container port. A single Spot worker has downtime during some replacements. Two eligible zones give AWS placement choices.

| Mode | Workers | Access and trade-off |
| --- | ---: | --- |
| Sleeping | 0 | Scheduled startup or explicit `wake`. API calls and tunnels cannot wake a sleeping worker. |
| Paused | 0 | A stored pause blocks scheduled and manual starts until `resume`. |
| Personal, default | 1 when awake | One private SSM tunnel. No inbound rule. Terraform owns the configuration and the controller owns live capacity. |
| Expanded, explicit opt-in | 1–2 when awake | A second full replica or the optional HTTPS ALB increases costs. Recalculate the target before enabling either. |

### Monthly cost model

Use a **$0.25 per worker-hour Spot ceiling**, an **effective allowance of 113 worker-hours per month** and a **$4.50 reserve** for the secret, logs, automation, state storage, small transfers and replacement overhead. The ceiling covers EC2 compute only. Paris `g6.xlarge` Spot ranged from $0.10 to $0.23 in the 30 days to 2026-12-28, so a lower ceiling would block some starts. AWS charges the market price, so actual spend should normally be below this estimate. The allowance is a conservative planning control, not an AWS spending limit.

| Item | Budget assumption in USD |
| --- | ---: |
| Spot compute at ceiling | 113 × $0.25 = $28.25 |
| Worker public IPv4 | 113 × $0.005 ≈ $0.57 |
| 100 GiB gp3, deleted at termination | 113 / 730 × $9.28 ≈ $1.44 |
| Reserve including one $0.40 secret | $4.50 |
| **Estimated total at the ceiling** | **$34.75** |

For example, 22 weekdays at five **provisioned** hours each use 110 hours, about **$33.95** at the ceiling with the full reserve. This includes time spent loading, serving and waiting for the idle timeout. For a five-hour session with a ten-minute startup and a final 30-minute idle interval, plan on about four hours and twenty minutes of active use. A 23-weekday month at five provisioned hours per day exceeds 113 hours. Repeated starts or overlapping replacements also spend the allowance. Check regional prices on each rollout.

Output the conservative hourly rate and the effective worker-hour limit. Compute them from the selected price ceiling, worker IPv4 cost and gp3 size. For the default profile use `min(monthly_worker_hours, floor((monthly_budget_usd - reserve_usd) / hourly_rate))`. Validate positive headroom. Treat $0.005 per IPv4-hour and $0.0928 per GiB-month as configurable Paris estimates. The default inputs give 113 hours and a worker cost of about $30.25. The `monthly_worker_hours` default of 180 is only an upper cap and takes effect if the price ceiling is lowered or the budget raised. Never fall back to On-Demand. Enabling a two-zone public ALB adds roughly $26.62/month before traffic, even when sleeping. Show that separately and require an explicit cost acknowledgement for expanded configurations. Billing delays, prolonged inference, other usage, tax and price changes can push actual spend over the target.

## 3. Repository and tooling

Use one Terraform root. Split by responsibility without introducing a module for each resource. Adapt paths to existing repository conventions if needed.

| Path | Required content |
| --- | --- |
| `infra/versions.tf`, `infra/providers.tf` | Tool and provider constraints, region, AWS account guard and common tags |
| `infra/variables.tf`, `infra/locals.tf`, `infra/outputs.tf` | Typed inputs, validations, deterministic naming and non-secret outputs |
| `infra/network.tf`, `infra/iam.tf`, `infra/secrets.tf` | VPC, rules, roles and API key generation |
| `infra/compute.tf`, `infra/ecs.tf`, `infra/https.tf` | Launch template, Auto Scaling group, ECS, logs and optional ALB |
| `infra/automation.tf`, `infra/budget.tf` | EventBridge Scheduler, Lambda, DynamoDB, alarms, notification plumbing and AWS Budgets |
| `automation/controller.py`, `automation/activity.py` | Bounded Python Lambda controller and host-local idle observer |
| `tests/test_controller.py`, `tests/test_activity.py` | Fake-clock, mocked AWS and synthetic metrics tests, including interrupted and duplicated events |
| `infra/templates/worker.sh.tftpl` | Idempotent Amazon Linux 2023 bootstrap with no credentials |
| `infra/terraform.tfvars.example`, `infra/backend.tf.example`, `infra/backend.hcl.example` | Safe sample configuration and opt-in remote state |
| `infra/tests/*.tftest.hcl` | Mocked Terraform plan tests |
| `scripts/client.py`, `tests/test_client.py` | Python standard-library operator CLI, unit tests and live smoke command |
| `CLAUDE.md` | Under 40 lines: purpose, link to this spec, the local check commands, and the rules that no AWS call or deployment runs without an operator request and that only the controller sets desired capacity |
| `lefthook.yml` | pre-commit: `terraform fmt -check`. pre-push: unit tests with at least 70% Python coverage. commit-msg: conventional commits. |
| `README.md`, `.gitignore`, `infra/.terraform.lock.hcl` | Runbook, exclusions and the actual lock file generated by Terraform |

Use this version policy. Commit provider checksums from a successful init. Never invent checksums or hand-edit the lock file.

```hcl
terraform {
  required_version = ">= 1.11.0, < 2.0.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.0.0, < 7.0.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = ">= 2.4.0, < 3.0.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.7.0, < 4.0.0"
    }
  }
}
```

Run every command that reaches AWS through `aws-vault exec $AWS_PROFILE -- <command>`, including Terraform with a remote backend and `scripts/client.py`. Inline commands in this spec omit the prefix for brevity, but the runbook must show it. The code itself uses the normal AWS credential chain, which reads the variables that `aws-vault` sets. Set the AWS provider's `allowed_account_ids` from the required account input. Never put access keys in HCL or examples.

**State.** Keep local test setup independent of a backend. Supply a separate example for `backend "s3" {}` with partial configuration. For a shared deployment use a pre-existing private, versioned S3 bucket, a unique key per account and environment, encryption, `use_lockfile = true` and least-privilege state and lock-object permissions. The workload must not own or destroy its backend. Document init and state migration separately. Ignore `.terraform/`, state and backups, real variable and backend files, plans, crash logs, Python caches and secrets. Ignore locally packaged Lambda archives. Track the examples and provider lock file.

## 4. Terraform interface

| Input | Type and default | Validation and use |
| --- | --- | --- |
| `aws_account_id` | string, required | Exactly 12 digits. Use a dummy ID only in mocked tests. |
| `region` | string, `eu-west-3` | All regional resources, including the certificate, use this region. |
| `name` | string, `ministral-spot` | Lowercase letters, digits and hyphens. Keep generated resource names within AWS length limits. |
| `availability_zones` | list of strings, `["eu-west-3b", "eu-west-3c"]` | Exactly two distinct standard zones in the selected region. Check offerings before deployment. G6 was not offered in `eu-west-3a` when checked on 2026-12-28. |
| `workers` | number, `1` | Target when awake. Allow 0 for disabled, 1 for personal and 2 for an experiment, only with expanded cost opt-in. Both workers serve the same model and share the monthly allowance. Runtime desired capacity starts at 0. |
| `instance_types` | list of strings, `["g6.xlarge"]` | Nonempty, unique subset of `g6.xlarge` and `g6.2xlarge`. The larger size needs expanded cost opt-in. |
| `spot_max_price` | string, `"0.25"` | Positive decimal USD per instance-hour, up to four fractional digits. Reject more than 0.25 in the default profile. |
| `allow_expanded_costs` | bool, `false` | Explicit acknowledgement for HTTPS, two workers, larger instance types or higher Spot ceilings. Keep the runtime allowance active. |
| `schedule_enabled` | bool, `true` | Enables only the weekday wake event. Never disable idle checks or cost accounting with this flag. |
| `startup_cron` | string, `"cron(0 9 ? * MON-FRI *)"` | EventBridge Scheduler expression, one scheduled wake per local date at most. Reject rate expressions and invalid cron. |
| `schedule_timezone` | string, `"Europe/London"` | IANA time zone, with automatic daylight saving adjustment. |
| `idle_timeout_minutes` | number, `30` | Positive integer. Count continuously observed idle time after readiness. |
| `monthly_budget_usd`, `reserve_usd` | numbers, `35` and `4.50` | Target and allowance for ancillary services. Reserve must be positive and less than target. |
| `monthly_worker_hours` | number, `180` | Positive integer upper cap. The effective limit is the lower value from section 2, 113 by default. Count aggregate worker time in UTC billing months. |
| `ipv4_hourly_usd`, `gp3_gib_month_usd` | numbers, `0.005` and `0.0928` | Positive inputs for cost estimation. Review if the region changes. |
| `budget_email` | string, required | Validate email syntax. Supply privately at deployment. Never guess a recipient. |
| `budget_scope` | string, `"account"` | Allowed values `account` or `project`. Project mode requires an activated cost allocation tag. |
| `actual_alerts_usd` | list of numbers, `[25, 30, 35]` | Three increasing positive thresholds with the final value equal to the monthly target. |
| `ami_id` | nullable string, `null` | Optional tested regional ECS GPU AMI override. Otherwise resolve the public SSM parameter in section 5. |
| `root_volume_gib` | number, `100` | Integer at least 100. Encrypted gp3. |
| `vllm_image` | string, `vllm/vllm-openai:v0.36.0` | Allow a tested release or immutable digest. Reject floating tags. |
| `model_id` | string, `mistralai/Ministral-3-8B-Instruct-2512` | Hugging Face `owner/name`. Must be public and ungated. |
| `model_revision` | string, `d2ff65a33fc5f72d77a65a2bc366feefd44ca320` | Full 40-character lowercase commit hash, used for model and tokenizer. Reject branches and tags. Change together with `model_id`. |
| `served_model_name` | string, `ministral-8b` | Alias clients send. Letters, digits, dots, underscores and hyphens. |
| `vllm_extra_args` | list of strings, the four model-specific flags in section 7 | One array element per token. Replace when the model changes. Reject `--api-key`, `--trust-remote-code` and any flag this spec already sets, including the `--flag=value` form. |
| `max_model_len`, `max_num_seqs` | numbers, `8192` and `4` | Positive integers. Treat increases as performance changes requiring a GPU test. |
| `gpu_memory_utilization` | number, `0.90` | Greater than zero and less than one. |
| `api_key_version` | number, `1` | Positive integer. Increment deliberately to rotate. |
| `https` | nullable object, `null` | When present require `certificate_arn` and `client_ipv4` together. Certificate must match account and region. Accept only a single IPv4 address without a prefix. |
| `tags` | map of strings, `{}` | Add project and management tags and propagate them to EC2 resources. |

Use blocking validation or preconditions for invalid combinations. Include the example below in `infra/terraform.tfvars.example`, along with a commented shared configuration. Replace the fictional values locally before a real plan. Alert addresses may appear in Terraform state, so treat state as private.

```hcl
aws_account_id       = "123456789012"
budget_email         = "operator@example.invalid"
budget_scope         = "account"
workers              = 1
instance_types       = ["g6.xlarge"]
spot_max_price       = "0.25"
https                = null
schedule_enabled     = true
startup_cron         = "cron(0 9 ? * MON-FRI *)"
schedule_timezone    = "Europe/London"
idle_timeout_minutes = 30
monthly_budget_usd   = 35
monthly_worker_hours = 180
reserve_usd          = 4.50
actual_alerts_usd    = [25, 30, 35]

# Model. Change these together. vllm_extra_args holds model-specific flags only.
model_id          = "mistralai/Ministral-3-8B-Instruct-2512"
model_revision    = "d2ff65a33fc5f72d77a65a2bc366feefd44ca320"
served_model_name = "ministral-8b"
vllm_extra_args = [
  "--tokenizer-mode", "mistral",
  "--config-format", "mistral",
  "--load-format", "mistral",
  "--language-model-only",
]
```

**Outputs** — Expose `region`, `asg_name`, `cluster_name`, `service_name`, `log_group_name`, `api_secret_arn`, `model_id`, `served_model_name`, `worker_security_group_id`, `resolved_ami_id` and `local_base_url`. Include `alb_dns_name`, `alb_zone_id` and `target_group_arn` only when enabled, or return null. Also expose `controller_name`, `wake_schedule_name`, `budget_name`, `budget_scope`, `hourly_rate_usd`, `effective_worker_hours` and `planned_monthly_usd`. Never expose secret values. Discover instance IDs at runtime because Spot hosts change.

## 5. Network, worker and scaling requirements

### Network

- Create a dedicated VPC `10.72.0.0/16` with DNS support and hostnames. Create two public subnets `10.72.1.0/24` and `10.72.2.0/24`, one per configured zone. Associate a route table with each subnet and route `0.0.0.0/0` via an internet gateway.
- Assign each worker a public IPv4 address on its primary interface for outbound HTTPS. No NAT gateway, Elastic IP, key pair, SSH or inbound internet rule. Private operator access describes the tunnel. The hosts occupy public subnets.
- Use dedicated security groups. Permit worker egress on TCP 443 for AWS APIs, container pulls and model downloads. Use the VPC resolver and Amazon time service. Remove default unrestricted egress. Default worker ingress is empty. Only section 8 may add ingress.
- Make subnet associations, the outbound route, the instance profile and role policy attachments available before launching workers. Use consistent standalone security group rule resources to avoid dependency cycles.

### Launch template

- Use `aws_launch_template`, Linux x86-64, and the Amazon ECS-optimised Amazon Linux 2023 **GPU** AMI. Read `/aws/service/ecs/optimized-ami/amazon-linux-2023/gpu/recommended/image_id` from SSM unless `ami_id` is set. Pin a tested AMI ID when a stable production rollout is needed.
- Require IMDSv2 tokens, metadata hop limit 1 and no metadata access from the bridge container. Set the AMI root device to encrypted gp3, delete on termination, using `root_volume_gib`. Do not create a second disk in place of resizing the root disk.
- Render the bootstrap with `templatefile` and base64-encode it exactly once. Use the actual ECS cluster name. Configure the ECS agent before it registers. Ensure the SSM agent is installed and enabled. Avoid blocking cloud-init on a service that itself waits for cloud-init.
- Write the following settings once to `/etc/ecs/ecs.config`. Substitute the cluster name through the template.

```text
ECS_CLUSTER=${cluster_name}
ECS_ENABLE_GPU_SUPPORT=true
ECS_ENABLE_SPOT_INSTANCE_DRAINING=true
ECS_ENABLE_AWSLOGS_EXECUTIONROLE_OVERRIDE=true
ECS_IMAGE_PULL_BEHAVIOR=prefer-cached
```

### Auto Scaling group

Use `aws_autoscaling_group` and `mixed_instances_policy`. Configure both subnet IDs. Each eligible size has one NVIDIA L4 with 24 GB nominal VRAM. The xlarge has 4 vCPUs and 16 GiB host RAM. The 2xlarge has 8 vCPUs and 32 GiB host RAM.

| Setting | Requirement |
| --- | --- |
| Capacity | `min_size = 0`, initial `desired_capacity = 0`, `max_size = max(1, var.workers)`. Set `lifecycle { ignore_changes = [desired_capacity] }` on the group. Only the controller manages live desired capacity. Terraform still owns all other settings. |
| Purchase | `on_demand_base_capacity = 0`, `on_demand_percentage_above_base_capacity = 0`, `spot_allocation_strategy = "price-capacity-optimized"`, `spot_max_price = var.spot_max_price` |
| Placement | One override per configured type. Leave the launch template's market options unset. The mixed policy owns purchasing. |
| Recovery | `capacity_rebalance = true`, EC2 health checks, bounded capacity wait such as `15m`. The controller also enforces the runtime launch deadline in section 5.1, independently of Terraform. |
| Updates | Reference the launch template's numeric `latest_version`. Use a rolling instance refresh for launch template changes. Permit stop-before-start if no spare capacity exists. Report downtime and check refresh completion separately. |
| Targets | ASG owns `target_group_arns`. Use an empty list when HTTPS is off and the optional target group ARN when on. Do not also register targets via ECS or per-instance Terraform attachments. |

A Spot interruption can terminate a stream before the replacement is ready. Rebalancing can temporarily increase the worker count and bill. An ECS daemon on a replacement must download the image and model again. Keep no authoritative application data on the host. A single worker is suitable only for interruptible use.

### 5.1 Scheduled startup, idle shutdown and monthly runtime

**One capacity owner.** Use two `aws_scheduler_schedule` resources invoking the same small Python Lambda outside the VPC. Use a DynamoDB on-demand table for controller state and worker observations. Keep its records outside Terraform state and retain monthly counters across ordinary deployments. Use `archive_file` with a source hash for repeatable Lambda packaging. Use the Lambda runtime's AWS SDK or package pinned dependencies. Provision everything in Terraform. No host is required to wake the service. Do not create a second ASG schedule or another independent scaler.

```mermaid
flowchart TD
    Wake["Weekday start or operator wake"] --> Gate{"Paused or hours exhausted?"}
    Gate -->|Yes| Off["Keep desired capacity at zero"]
    Gate -->|No| Start["Request one Spot worker by default"]
    Start --> Ready["Load vLLM and establish a healthy baseline"]
    Ready --> Observe["Sample running, waiting and completed inference"]
    Observe -->|Busy or counters changed| Reset["Reset idle clock"]
    Reset --> Observe
    Observe -->|Missing or stale| Alert["Block idle stop and report persistent gaps"]
    Alert --> Observe
    Observe -->|30 minutes idle| Check{"Fresh confirmation from all workers?"}
    Check -->|No| Observe
    Check -->|Yes| Off
```

**Scheduling and on-demand use**

- Set `schedule_expression = var.startup_cron`, `schedule_expression_timezone = var.schedule_timezone` and flexible window `OFF`. The default weekday start follows London local time through GMT and BST. A disabled schedule or `workers = 0` prevents scheduled wakes. No automatic weekend start. The operator can still wake manually when scheduling alone is disabled.
- Set a separate `rate(1 minute)` tick for accounting, idle checks and fault detection. A tick never wakes an idle group. Both schedules send explicit actions and `<aws.scheduler.scheduled-time>`. Use bounded retries. Reject stale wake events more than five minutes late. Deduplicate by schedule and local date, even after an idle stop. Disable scheduled retries after their validity window. Set the Scheduler role trust to `scheduler.amazonaws.com` restricted by source account and schedule group. Enable starts only after the ledger, runtime checks, budget and controller permissions are ready.
- For an accepted wake, use `SetDesiredCapacity` for the configured target, with minimum capacity kept at zero. Repeated requests while awake do not increase capacity or reset the idle clock. Do not run a synthetic chat at each tick. Only an explicit wake or a later scheduled occurrence can relaunch the service. Do not queue user prompts while off.
- If no instance is acquired within 15 minutes, cancel outstanding demand by setting desired capacity to zero. If a new deployment never starts a running task within 30 minutes, cancel that failed launch and report it. Check for other active workers first. Never infer idle solely from missing telemetry. If a running task cannot be verified, alert the operator, suppress repeat wakes and preserve possible in-flight work. Issue an alert on continued cold-start or monitoring failure so a failed rollout cannot consume the month silently.

**Worker activity**

1. Install `automation/activity.py` as a supervised systemd service on each EC2 host. Use Python 3 and a verified AWS SDK or CLI. Keep rendered launch data below EC2's 16 KiB raw user-data limit, for example with a compressed embedded observer. Verify prerequisites on the selected AMI. The monitor uses IMDSv2 for its own instance ID and reads only local `http://127.0.0.1:8000/health` and `/metrics`. No public monitoring port, request content or vLLM API key is needed.
2. Poll every 15 seconds. Parse Prometheus samples by **exact metric name** and sum all applicable series for this model. Treat any positive `vllm:num_requests_running` or `vllm:num_requests_waiting` as busy. Detect short requests between polls via increases in `vllm:request_success_total`, `vllm:prompt_tokens_total` or `vllm:generation_tokens_total`. Verify the names and pre-first-request behaviour against the pinned image. Never equate an absent required metric with zero. Unit-test actual sample formats.
3. Start the configured idle clock (1,800 seconds by default) at the first healthy, valid idle baseline. Reset it on work, completion, counter reset, observer or task restart, probe failure, missing gauge, ambiguous data or a gap over 45 seconds. Use monotonic elapsed time locally. Keep running and queued requests protected for their entire duration. Health probes, metrics scraping, model listing, a connected SSM tunnel and generic CPU or GPU activity must never extend the window by themselves. A real smoke inference does count.
4. Publish a small timestamped record per host, keyed by `worker#<instance-id>`. Include boot or task identity, sample sequence, ready flag, busy flag, uninterrupted idle seconds and observation time. Include no prompts, tokens or headers. Set a TTL for cleanup only. Give the host role only `dynamodb:PutItem` on the heartbeat key prefix of this table. Use `dynamodb:LeadingKeys` and a non-null condition. Deny writes to controller, lease and accounting keys.
5. On each tick read actual ASG membership and ECS task health. Use strongly consistent reads for current hosts. Ignore retired host records. Require matching samples no older than 45 seconds from every active host, no pending launch, replacement or deployment, and a stable fleet. After the full idle window, wait up to 20 seconds for a newer idle sample from each host and verify unchanged membership immediately before scaling. Give the Lambda sufficient timeout and use a conditional state check to supersede stale stop decisions. Cancel if activity resumed or any evidence is stale. Set the group's desired capacity to zero once, then verify scale-in. Never stop just the container or an individual EC2 instance, since its controller would replace it.
6. Expect normal scale-in to begin about 30–32 minutes after last activity, allowing for sampling and confirmation. A request arriving between the final check and termination can still fail. Document this race, the loss of the tunnel and the need to wake again. Never silently resubmit requests.

**Runtime and cost controls**

- Use DynamoDB conditional writes or a short expiring lease to serialise changes between scheduler and operator events. Keep the last accounting time, worker count, month, consumed worker-seconds, pause state, last scheduled occurrence and any pending transition. Reconcile unfinished operations with actual ASG state after transient failures. Never double-count a retried event.
- On each tick and capacity change, account elapsed wall time using the previous observed worker count. During startup conservatively count at least the outstanding requested capacity. Include pending, serving and terminating instances until release and count overlap separately. Use the greater of requested and observed count to avoid counting the same worker twice. Split intervals at UTC month boundaries and never reset a manual pause. When both counts are zero, consume zero hours. This conservative estimate can differ from AWS billing.
- Before each wake, check the ledger. Reject starts when paused, when `workers = 0`, when the allowance is exhausted, when accounting is unavailable or when too little time remains for a useful session. Reserve one idle window plus 15 minutes of startup per requested worker for admission. Treat the ledger as the early control because AWS billing data arrives late.
- At the effective monthly allowance, block new starts until the next UTC month, alert once and request a graceful stop as soon as all current workers are verifiably idle, without an additional 30-minute wait. Never cut off a known active or queued generation to enforce the estimate. A continuous workload or telemetry outage can therefore exceed the target. Alert on ongoing overrun. Do not perform a midnight restart.
- Limit the Scheduler role to invoking the specified Lambda. Limit the Lambda role to this group’s `autoscaling:SetDesiredCapacity`, necessary describe/list calls, this table, its logs and its alert topic. Use read-only wildcard permissions only for APIs that require them. No arbitrary group name or target capacity from callers. Deny direct scaling to the host and application. Keep the controller independent of instance and task credentials.
- Log a successful tick marker on each controller cycle and derive a single CloudWatch heartbeat metric with a log filter. Treat three consecutive missing one-minute periods as a fault. Use a dedicated SNS topic with a subscription to `budget_email` for controller faults, runtime exhaustion and missing ticks. Document the email confirmation step. Set a bounded log retention period and deduplicate repeated notifications. Alarm on Lambda errors and missing successful ticks, including the zero-worker state. Keep the tick inexpensive, log transitions rather than every sample and include alerting costs in the reserve.

### 5.2 AWS Budgets email alerts

Create an `aws_budgets_budget` with `budget_type = "COST"`, `time_unit = "MONTHLY"`, `limit_unit = "USD"` and a default limit of `"35"`. Use direct AWS Budgets email subscribers for the following four notifications. These are independent of the controller's SNS notifications.

| Spend | Type | Purpose |
| --- | --- | --- |
| $25 | ACTUAL | Review runtime and check for idle or duplicate resources. |
| $30 | ACTUAL | Consider pausing scheduled starts for the rest of the month. |
| $35 | ACTUAL | Investigate any overrun and confirm the worker is sleeping. |
| $35 projected | FORECASTED | Review likely month-end spend before crossing the target. |

Use `comparison_operator = "GREATER_THAN"`, `threshold_type = "ABSOLUTE_VALUE"`, `subscriber_email_addresses = [var.budget_email]` and thresholds from the inputs. The forecast threshold follows `monthly_budget_usd`. Verify the resulting budget, scope, notifications and destination in AWS after deployment. Test the controller notification path using a labelled synthetic message only when authorised. Do not spend real money to cross a threshold.

- **Account scope** is the default and includes other workloads visible to the billing account. Surface this in the example and outputs. Use a dedicated workload account when practical. An account-wide notification must never shut down unrelated services.
- **Project scope** applies a consistent `Project = var.name` tag to taggable resources, including EC2 instances and EBS volumes through launch template tag specifications. Use the activated billing tag filter `TagKeyValue` with value `format("user:Project$%s", var.name)`. Verify activation with the billing owner. It can take a day for tags to appear and another refresh to show costs. Untagged or shared services may be excluded. Never silently claim full project coverage.
- Standard AWS cost budgets typically refresh every 8–12 hours. Forecasts may take about five weeks of usage history to become available. The emails are advisory. Keep the runtime control independent and never treat the $35 target as a guaranteed bill cap.

## 6. Identity, secrets and logs

**Instance role.** Create an EC2 trust policy and instance profile. Attach `AmazonEC2ContainerServiceforEC2Role` under the AWS service-role path and `AmazonSSMManagedInstanceCore`, or implement equivalent narrower permissions. Keep access to the inference secret and scaling permissions off this role. Add only the heartbeat write permission from section 5.1 for automation.

**Task execution role.** Trust `ecs-tasks.amazonaws.com` with source account and ECS ARN restrictions. Grant `secretsmanager:GetSecretValue` only on this deployment's secret, and `logs:CreateLogStream` and `logs:PutLogEvents` only for the service log streams. Create the log group with seven days of retention. Use the AWS-managed Secrets Manager encryption key by default. Give the application no task role and no static AWS credentials.

**Operator.** Document the minimum separate permissions to read service status, open the SSM port forwarding document for tagged workers, manage the operator's own sessions, read the applicable logs and retrieve the bearer key for testing. Limit controller invocation to authorised operators and Scheduler. Limit pause, stop, resume and wake to operators allowed to control spend. Restrict state access to infrastructure operators. No public client may receive AWS credentials.

**Key lifecycle.** Use the Terraform ephemeral resource and write-only field below. Use a name prefix for the secret and a seven-day recovery window. A `sensitive` flag alone still allows plaintext persistence in state.

```hcl
ephemeral "random_password" "api" {
  length  = 48
  special = false
}

resource "aws_secretsmanager_secret" "api" {
  name_prefix             = "${var.name}/vllm-"
  recovery_window_in_days = 7
}

resource "aws_secretsmanager_secret_version" "api" {
  secret_id                = aws_secretsmanager_secret.api.id
  secret_string_wo         = ephemeral.random_password.api.result
  secret_string_wo_version = var.api_key_version
}
```

Inject `VLLM_API_KEY` through the ECS container's `secrets` list using the secret ARN. Never fetch the value through a Terraform data source or place it in task JSON, user data, command arguments, logs, outputs, Git or generated files. The ECS service must depend on the initial secret version and role permissions. Put the non-secret `api_key_version` in the task definition as an environment marker so incrementing it triggers a new task revision after secret creation. Existing tasks keep old credentials until replaced. Document mixed-key downtime during rotation and verify rejection of the old key after rollout.

## 7. ECS and vLLM runtime

Create an ECS cluster, an EC2-compatible task definition with `network_mode = "bridge"`, and an EC2 `DAEMON` service. Use `jsonencode` for container definitions. Reserve **one GPU per task** using `resourceRequirements`. Each active worker runs one independent model replica. Omit ECS `desired_count`, Fargate, ECS service autoscaling and the ECS load balancer block. Allow stop-before-start deployment with minimum healthy percent 0 and maximum percent 100. Keep ECS service AZ rebalancing off for daemon scheduling.

| Container property | Value |
| --- | --- |
| Name and image | `vllm`, `var.vllm_image` |
| User and memory | `2000:0`, CPU 2048 units, soft memory reservation 10240 MiB, shared memory 2048 MiB, essential container |
| Port and process | TCP host 8000 → container 8000. Entry point `["vllm", "serve"]`. Pass the remaining arguments below as individual array elements. |
| Model | `var.model_id` with `var.model_revision` for both model and tokenizer, then `var.vllm_extra_args`. The default is a public FP8 checkpoint. Use the checkpoint's existing quantisation. Do not enable remote code execution or install dependencies at boot. |
| Logging | `awslogs`, service log group, selected region, stream prefix `inference`. Disable request and output logging. |
| Readiness | Container-local HTTP GET `/health` on `127.0.0.1:8000` using Python 3. Require HTTP 200, interval 30 s, probe timeout 8 s, five retries, start period 300 s, stop timeout 60 s. |
| Cold starts | Allow up to 20 minutes of ECS service health grace for model loading. Verify the pinned provider accepts the setting for container health checks. If unavailable, implement an equivalent bounded startup check that cannot mark an unloaded model healthy. |

The reference process with default arguments is shown below. The `--tokenizer-mode`, `--config-format`, `--load-format` and `--language-model-only` flags come from `vllm_extra_args`. Build the other arguments from their own inputs. Inject the key from Secrets Manager. The process must never receive the key on the command line.

```bash
vllm serve mistralai/Ministral-3-8B-Instruct-2512 \
  --revision d2ff65a33fc5f72d77a65a2bc366feefd44ca320 \
  --tokenizer-revision d2ff65a33fc5f72d77a65a2bc366feefd44ca320 \
  --tokenizer-mode mistral \
  --config-format mistral \
  --load-format mistral \
  --language-model-only \
  --served-model-name ministral-8b \
  --host 0.0.0.0 --port 8000 \
  --max-model-len 8192 \
  --max-num-seqs 4 \
  --gpu-memory-utilization 0.90 \
  --enforce-eager \
  --disable-log-requests \
  --disable-log-outputs
```

Set `HOME=/home/vllm` and `HF_HOME=/home/vllm/.cache/huggingface` with writable cache directories. Set `HF_HUB_DISABLE_TELEMETRY=1`, `VLLM_NO_USAGE_STATS=1`, `HF_HUB_DOWNLOAD_TIMEOUT=120`, `HF_XET_NUM_CONCURRENT_RANGE_GETS=4`, `OMP_NUM_THREADS=2` and `NVIDIA_DRIVER_CAPABILITIES=compute,utility`. Use Docker Hub and Hugging Face for downloads. Inference must not forward prompts to these services.

The default 8,192 tokens include the formatted prompt and generated answer together. Four active sequences are a scheduler limit. The model weights, KV cache and runtime overhead must fit in one 24 GB L4. Actual throughput, concurrency at maximum context and latency require measurement. Start with eager mode to limit compilation costs.

## 8. Optional shared HTTPS endpoint

Create these resources only when `https` is non-null and `allow_expanded_costs = true`. Require an existing issued regional ACM certificate and one fixed trusted public client IPv4 address. Use `/32` when creating the ALB ingress rule. Reject broader prefixes. Never open TCP 8000, SSH or an unrestricted listener to the internet.

1. Create an internet-facing IPv4 ALB in both subnets. Its security group accepts TCP 443 from the allowed address and sends TCP 8000 only to the worker security group. The worker group permits TCP 8000 only from the ALB group.
2. Terminate TLS at the ALB with `ELBSecurityPolicy-TLS13-1-2-2021-06` or a documented compatible successor. No HTTP listener. Set 180 seconds idle timeout for streaming and drop invalid header fields.
3. Use an instance target group, HTTP 8000 inside the VPC, `/health` status 200, 15-second interval, 5-second timeout, two successes or failures and a 60-second deregistration delay. The ASG attaches the group once. Ensure the listener and rules exist before reporting shared access ready.
4. Forward only the two exact method/path pairs below. The default action returns a fixed 404. Keep `/health`, `/metrics`, `/invocations`, docs and all other paths inaccessible externally. The API key alone does not protect every vLLM path.
5. Output the ALB DNS name and zone ID. Document an external CNAME or Route 53 alias for a hostname covered by the certificate. The client must verify the certificate using that hostname. Do not create or change hosted zones automatically.

| Method and path | Expected behaviour |
| --- | --- |
| `GET /v1/models` | With a valid bearer token, HTTP 200 and `data[].id` containing `var.served_model_name`. |
| `POST /v1/chat/completions` | With a valid token, return a JSON answer or server-sent events when `stream` is true. |
| Missing or incorrect token on either route | HTTP 401 or 403 after the service is ready. |
| Every other method/path through the ALB | HTTP 404 for an allowed source. A disallowed IP should not establish an HTTPS connection. |

If every registered target is unhealthy, an ALB can still route to those targets. Clients must handle connection failures, 5xx responses and broken streams. Retry discovery with bounded backoff. Never silently replay an interrupted generation.

## 9. Operator client and runbook

Implement `scripts/client.py` for Python 3.10+ with AWS CLI v2 and the Session Manager plugin. Resolve the repository path from the script. Read non-secret metadata from `terraform -chdir=infra output -json` with no shell interpolation. Support an optional metadata file exported by the deployer containing only the named non-secret outputs, so an operator need not receive state access. Pass region explicitly and use the credentials supplied by `aws-vault`. Do not use shell tracing, log response bodies on errors or pass credentials on command lines.

| Command after `python3 scripts/client.py` | Behaviour |
| --- | --- |
| `status` | Show whether the service is sleeping, starting, serving, paused or budget-blocked. Include desired and observed hosts, recent failures, ECS and ALB health, tunnel targets, current idle duration, last action, next scheduled start in local time, estimated worker-hours used and remaining, and an estimate labelled separately from billed spend. |
| `wake` | Invoke the controller for a manual session. Enforce the same budget and pause rules. Report the target and cold-start status. |
| `stop` | Request scale-to-zero once all workers are confirmed clear of running and queued work. Do not disable the next scheduled start. |
| `pause` | Persist the pause first, then request a graceful stop. Reject scheduled and manual starts until resumed. Report if still draining. |
| `resume` | Clear the manual pause only. Leave the group sleeping until `wake` or the next scheduled start. Never clear the budget lock. |
| `tunnel --port 18000 --wait 1800` | Select a running, healthy service task on a connected, ACTIVE ECS container instance with an online SSM agent. Ignore draining and stale instances. Discover the EC2 ID on every run. Use `AWS-StartPortForwardingSession` from local loopback to host port 8000. Wait with a deadline and clear failure messages. Exit promptly when off, paused, blocked or the port is taken. Suggest `wake` only if allowed. Opening a tunnel must not start compute. |
| `smoke --port 18000` | Through an active trusted local tunnel, test health and unauthenticated rejection before retrieving the secret in memory. Verify a wrong key, model discovery, ordinary chat and streamed chat. Never follow redirects or proxy the token. Return nonzero on failure. |
| `logs` | Tail the correct CloudWatch log group, initially showing the previous 30 minutes. |

The local base URL is `http://127.0.0.1:18000/v1`. For shared access use `https://<certified-hostname>/v1`. Set `Authorization: Bearer <token>` and `Content-Type: application/json`. Provide a working example in the runbook using the OpenAI Python client with an explicit base URL, model alias and no automatic generation retries. Keep real credentials out of the example.

Use this synthetic request for verification, with `model` set from the `served_model_name` output. The default is shown. Repeat with `stream` set to `true`. Accept a nonempty `choices[0].message.content` for ordinary chat. For streaming require at least one text delta and a terminal `[DONE]` event.

```json
{
  "model": "ministral-8b",
  "messages": [{"role": "user", "content": "Reply with the word ready."}],
  "temperature": 0,
  "max_tokens": 20,
  "stream": false
}
```

### Deployment workflow to document

Preflight with the operator's selected AWS profile. Confirm the account, region, Spot quota, offered instance types per zone, recent Linux prices, GPU AMI, image availability and IAM permissions. A listed type may have no spare capacity. A `g6.xlarge` consumes four G/VT Spot vCPUs and a `g6.2xlarge` consumes eight. Allow room for overlap when replacing workers.

```bash
export AWS_REGION=eu-west-3
aws-vault exec $AWS_PROFILE -- aws sts get-caller-identity
aws-vault exec $AWS_PROFILE -- aws ec2 describe-instance-type-offerings --location-type availability-zone \
  --filters Name=instance-type,Values=g6.xlarge,g6.2xlarge \
  --query 'InstanceTypeOfferings[].[Location,InstanceType]' --output table
aws-vault exec $AWS_PROFILE -- aws ec2 describe-spot-price-history --instance-types g6.xlarge g6.2xlarge \
  --product-descriptions 'Linux/UNIX' \
  --start-time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --query 'SpotPriceHistory[].[AvailabilityZone,InstanceType,SpotPrice]' --output table
aws-vault exec $AWS_PROFILE -- aws service-quotas list-service-quotas --service-code ec2 \
  --query "Quotas[?QuotaName=='All G and VT Spot Instance Requests'].[QuotaName,Value]" \
  --output table
```

From the repository root, prepare `infra/terraform.tfvars` from the example. Enter the confirmed account ID and a real alert address, verify budget scope, select two offered zones and review the London weekday schedule. Confirm permission to create the budget and control resources. If an existing environment is being updated, inspect its live capacity first. Do not replace the ASG or interrupt an active session just to transfer capacity ownership. Configure the chosen state backend before the first apply. Show how to run the following as separate stages. For S3 use `terraform -chdir=infra init -backend-config=backend.hcl` with the backend block installed.

```bash
aws-vault exec $AWS_PROFILE -- terraform -chdir=infra init
aws-vault exec $AWS_PROFILE -- terraform -chdir=infra plan -out=deploy.tfplan
aws-vault exec $AWS_PROFILE -- terraform -chdir=infra show deploy.tfplan
```

Review costs, security group rules, IAM and planned replacements. Apply the saved plan only for an authorised deployment. Protect saved plans and remove them after use.

```bash
aws-vault exec $AWS_PROFILE -- terraform -chdir=infra apply deploy.tfplan
aws-vault exec $AWS_PROFILE -- python3 scripts/client.py status
```

Confirm the SNS subscription and verify the billing notifications. The first apply leaves a new fleet at zero until a scheduled or manual start. For an authorised live test, start one paid session explicitly.

```bash
aws-vault exec $AWS_PROFILE -- python3 scripts/client.py wake
aws-vault exec $AWS_PROFILE -- python3 scripts/client.py tunnel
```

Leave the tunnel open. In a second terminal run `python3 scripts/client.py smoke`. If the host disappears, rerun the tunnel command to find its replacement. Do not claim a seamless failover.

### Operating changes

- **End a session.** Run `python3 scripts/client.py stop` or let the service stop after 30 idle minutes. A running tunnel does not count as activity. Verify desired capacity and instance count reach zero.
- **Skip future starts.** Use `python3 scripts/client.py pause` before holidays and `python3 scripts/client.py resume` afterwards. Follow with `wake` only if immediate access is needed. To disable the recurring wake through Terraform, set `schedule_enabled = false`. The accounting tick must continue.
- **Change model.** Check the licence, that the repository is public and ungated, vLLM support, and that it fits in 24 GB. Pause and verify zero workers. Set `model_id`, `model_revision`, `served_model_name` and `vllm_extra_args`, review `max_model_len` and `root_volume_gib`, then plan, apply, resume, wake and run `smoke`. The next cold start downloads the new weights.
- **Run a two-worker experiment.** Set `workers = 2` and `allow_expanded_costs = true` using the capacity steps below. Two workers use 8 G/VT Spot vCPUs, so an 8 vCPU quota leaves no room for overlap during replacement. They spend the monthly allowance twice as fast. The tunnel reaches one worker at a time. Return to `workers = 1` afterwards.
- **Change capacity.** Pause, verify zero workers, update the persistent `workers` target and review the Terraform plan. Apply and resume when appropriate. Changing this target controls the next wake. Do not fight the runtime controller by setting desired capacity manually. A paused deployment may still incur charges for the optional ALB, secret, state, controller, alarms and logs. To eliminate the ALB charge set `https = null`, review and apply.
- **Upgrade or roll back.** Pin the last known good AMI, container and model revision. Change one layer at a time. Inspect the task rollout or ASG refresh, run smoke checks and revert the configuration through Terraform if it fails. Never roll back a compromised key.
- **Diagnose a cold start.** Check ASG scaling events and quota first, ECS placement and stopped-task reasons next, then registry pulls, disk space, CUDA compatibility, model downloads and memory. For host memory pressure try `g6.2xlarge`. Both sizes have the same GPU memory. For GPU pressure reduce context or active sequences.
- **Teardown.** Pause, wait for scale-in and confirm the account, state key and resource list. Export accounting totals if needed. Remove the wake and tick schedules before deleting the controller. Verify deletion of alarms, managed notifications, budget and state table as well as compute. Use `terraform -chdir=infra plan -destroy -out=destroy.tfplan`, review, then use `terraform -chdir=infra apply destroy.tfplan` only for authorised removal. Verify instances, volumes, ALB and public IPv4 allocations are gone. Explain log deletion, the pending secret recovery window and external DNS cleanup. Preserve the backend, external certificate and any unrelated resources.

## 10. Verification and definition of done

### Required local checks

All tests must work without AWS credentials, a GPU or downloading model weights. Terraform may need registry access to install providers. Use `mock_provider "aws"` with realistic SSM and regional data. Use `command = plan` in every Terraform test run. Never use live AWS as a fallback. Run these commands in a clean checkout without a configured remote backend.

```bash
terraform -chdir=infra fmt -recursive
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra init -backend=false -input=false
terraform -chdir=infra validate
terraform -chdir=infra test
uvx coverage run --source=automation,scripts -m unittest discover -s tests -v
uvx coverage report --fail-under=70
```

Also render the bootstrap with a test cluster name and run `bash -n` and ShellCheck on the result. Test the controller and client with a fake clock, fixture metrics, stubbed SDK calls, mocked AWS CLI, Terraform output and HTTP responses. No live email or SNS messages during offline tests. Include each case below.

| Test | Pass condition |
| --- | --- |
| Default plan | Desired zero at creation, wake target one, only `g6.xlarge`, two eligible zones, 100% Spot at $0.25 ceiling, rebalancing, IMDSv2, disposable encrypted root disk, no ALB, inbound port or NAT. Terraform ignores runtime desired capacity only. |
| Variants | Disabled wake, persistent pause, `workers = 0`, optional two-worker target, AMI override and permitted alternate size. A different model, revision, alias and extra arguments appear in the task definition with no leftover default model flags. Require cost opt-in for expanded features. No ECS replica count. |
| Shared plan | With cost opt-in, exactly one ALB, one source `/32`, ALB-to-worker rule, two method/path rules, TLS, fixed 404, instance targets and no duplicate registration. |
| Invalid inputs | Reject duplicate zones, wrong region, unsupported size, invalid worker count, invalid memory settings, malformed model ID, non-commit revision, forbidden or duplicate vLLM arguments, incomplete HTTPS object, wrong certificate region/account, CIDR input, invalid price, missing email, malformed thresholds, invalid schedules, zero timeout, nonpositive budget headroom and unacknowledged expanded costs. |
| Task and identity | Parse JSON and assert GPU reservation, bridge port, daemon strategy, vLLM arguments, revision pins, health probe, ARN-only secret reference and restricted execution role. Ensure no persistent random password or plaintext secret data source exists. |
| Client safety | Exercise paused, cold, draining, replaced, offline and ready workers. Verify deadline, correct tunnel arguments, early abort on anonymous success, invalid token rejection, redirects, malformed streams, ordinary chat and no secret in captured output. |

### Cost automation tests

| Scenario | Required result |
| --- | --- |
| London schedule | Validate 09:00 local in winter and summer, no automatic weekend wake, no duplicate same-day restart, stale delivery rejected, and a new weekday start after the prior idle stop. |
| Quiet session | A ready, unused worker stays on at 1,799 seconds and becomes eligible at 1,800 seconds. Health and discovery probes do not reset the timer. Require fresh confirmation before the single scale-to-zero action. |
| Traffic | Test a short request between polls, abort, queued work, a stream over 30 minutes, new work during final confirmation and a second busy host. None permits a premature stop. |
| Faults | Simulate missing, reset and stale samples, instance replacement, cold-start deadline, a disabled schedule, controller retries and a missing tick. Avoid erroneous idle stops, duplicate launches and repeated alerts. |
| Accounting | Check UTC month rollover, 113-hour default effective limit, partial hours, two simultaneous workers, pending capacity, replacement overlap, a repeated tick and a pause spanning month-end. Reject a wake over allowance. A busy worker may finish before the budget stop. |
| Budget | Verify three actual and one forecast threshold, direct email subscriber, account and activated-project variants, cost model $34.75 at 113 hours, explicit cost opt-in and no unscoped scaling permissions. |

### Live acceptance after an authorised deployment

- [ ] A second unchanged plan with `-detailed-exitcode` returns 0 once resources converge. A changed AMI or other upstream change is identified and explained.
- [ ] Confirm initial capacity zero. Observe one authorised scheduled start in a test window, then restore the intended schedule. Verify that an unchanged Terraform plan after an automatic idle stop leaves the group at zero.
- [ ] Verify all four AWS Budgets email rules, correct scope, confirmed controller notifications and an active tick alarm. Do not wait for a real overrun.
- [ ] Wake manually, run smoke checks, leave the tunnel connected without inference for 30 minutes and verify automatic scale-in and root-volume deletion. Reconnect after a manual wake and verify `pause` prevents both types of wake. Verify that `resume` alone incurs no GPU charge.
- [ ] One healthy ECS daemon task runs per active GPU worker. The tunnel smoke test passes. Confirm no public path to EC2 port 8000.
- [ ] Only if the additional cost is approved, enable HTTPS and verify a valid request succeeds from the allowed IP. Verify rejection of bad credentials, other paths and disallowed sources. Turn HTTPS off and confirm the listener, ALB and worker ingress rule disappear.
- [ ] During a planned test window, check 1 → 0 → 1. Test two workers only with expanded cost approval. Verify replacement discovery after a worker refresh, reconnect the tunnel and confirm no generation is replayed.
- [ ] Increment `api_key_version`, confirm the new revision is healthy, verify that the prior key fails on all workers and confirm an unchanged plan does not rotate again.
- [ ] Record the hardware, model revision, cold-start time, time to first token, output tokens per second, GPU peak memory and failures at one and four concurrent requests using synthetic data. Do not promise a throughput target without measurements.
- [ ] Report what remains running and how to pause or remove it. Only test destruction in a disposable environment when authorised.

The local implementation is complete when the files, tests and runbook exist and the local checks pass. List any live tests that remain unrun. A deployment is verified only after the authenticated API checks pass.

## References for implementation

- [Mistral AI model card](https://huggingface.co/mistralai/Ministral-3-8B-Instruct-2512) · [Pinned model metadata](https://huggingface.co/mistralai/Ministral-3-8B-Instruct-2512/tree/d2ff65a33fc5f72d77a65a2bc366feefd44ca320)
- [vLLM v0.36.0](https://github.com/vllm-project/vllm/releases/tag/v0.36.0) · [Serving flags](https://docs.vllm.ai/en/stable/cli/serve/) · [Security and API key limitations](https://docs.vllm.ai/en/stable/usage/security/)
- [Terraform S3 state](https://developer.hashicorp.com/terraform/language/backend/s3) · [Write-only arguments](https://developer.hashicorp.com/terraform/language/manage-sensitive-data/write-only) · [Mock providers](https://developer.hashicorp.com/terraform/language/tests/mocking)
- [AWS Auto Scaling group](https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/autoscaling_group) · [ECS service](https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/ecs_service) · [Secret version](https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/secretsmanager_secret_version) · [Ephemeral password](https://registry.terraform.io/providers/hashicorp/random/latest/docs/ephemeral-resources/password)
- [ECS GPU workloads](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/ecs-gpu.html) · [ECS AMI parameters](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/retrieve-ecs-optimized_AMI.html) · [Spot draining](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/spot-instance-draining-linux-container.html)
- [ECS secret injection](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/secrets-envvar-secrets-manager.html) · [Session Manager forwarding](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-sessions-start.html) · [ALB health checks](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/target-group-health-checks.html)

- [EventBridge Scheduler and daylight saving](https://docs.aws.amazon.com/scheduler/latest/UserGuide/schedule-types.html) · [Scheduled event timestamps](https://docs.aws.amazon.com/scheduler/latest/UserGuide/managing-schedule-context-attributes.html) · [ASG desired capacity](https://docs.aws.amazon.com/autoscaling/ec2/APIReference/API_SetDesiredCapacity.html) · [Terraform lifecycle](https://developer.hashicorp.com/terraform/language/meta-arguments/lifecycle)
- [vLLM metric names](https://docs.vllm.ai/en/stable/design/metrics/) · [vLLM gauges](https://docs.vllm.ai/en/stable/usage/metrics/) · [DynamoDB access controls](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/specifying-conditions.html)
- [Terraform AWS Budgets](https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/budgets_budget) · [Budget update cadence](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html) · [Forecast history](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-best-practices.html) · [Activating cost allocation tags](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/activating-tags.html)
- [Paris Spot rates](https://sparecores.com/server/aws/g6.xlarge) · [gp3 rates](https://cloudcostdb.com/aws/storage/block/gp3/) · [Public IPv4 pricing](https://aws.amazon.com/vpc/pricing/) · [AWS Budgets pricing](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/) · [Scheduler pricing](https://aws.amazon.com/eventbridge/pricing/)
