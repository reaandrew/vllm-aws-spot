# vLLM on AWS Spot

A personal, OpenAI-compatible vLLM endpoint on one GPU Spot worker in Paris (`g6.xlarge` by default). It starts at 09:00 London time on
weekdays, stops after 30 minutes without inference and plans for about **$35 a month**. You reach it through an SSM
tunnel. Nothing is open to the internet by default.

The $35 is a target, not a cap. AWS billing data arrives late, and a busy worker is never cut off mid-request.

A second address, on port 8445, adds guardrails. See [guardrails/README.md](guardrails/README.md).

Background, results and findings are in [EXPERIMENT.md](EXPERIMENT.md).

| Path | Purpose |
| --- | --- |
| `infra/` | Terraform root and offline plan tests |
| `automation/controller.py` | Lambda that starts, stops and accounts for workers |
| `automation/activity.py` | Idle observer on each worker |
| `scripts/client.py` | Operator commands |

## Local checks

These need no AWS credentials. `lefthook install` runs the fast ones on commit and the rest on push.

```bash
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra init -backend=false -input=false
terraform -chdir=infra validate
terraform -chdir=infra test -var-file=terraform.tfvars.example
uvx coverage run --source=automation,scripts -m unittest discover -s tests
uvx coverage report --fail-under=70
```

## Deploy

You need Terraform 1.11+, AWS CLI v2, the Session Manager plugin, Python 3.10+ and `aws-vault`.

### 1. Preflight

```bash
export AWS_PROFILE=<profile> AWS_REGION=eu-west-3
aws-vault exec $AWS_PROFILE -- aws sts get-caller-identity
aws-vault exec $AWS_PROFILE -- aws ec2 describe-instance-type-offerings --location-type availability-zone \
  --filters Name=instance-type,Values=g4dn.xlarge,g6.xlarge,g6.2xlarge \
  --query 'InstanceTypeOfferings[].[Location,InstanceType]' --output table
aws-vault exec $AWS_PROFILE -- aws ec2 describe-spot-price-history --instance-types g4dn.xlarge g6.xlarge g6.2xlarge \
  --product-descriptions 'Linux/UNIX' --start-time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --query 'SpotPriceHistory[].[AvailabilityZone,InstanceType,SpotPrice]' --output table
aws-vault exec $AWS_PROFILE -- aws service-quotas list-service-quotas --service-code ec2 \
  --query "Quotas[?QuotaName=='All G and VT Spot Instance Requests'].[QuotaName,Value]" --output table
```

A `g4dn.xlarge` or `g6.xlarge` uses 4 vCPUs of the G and VT Spot quota and a `g6.2xlarge` uses 8. Allow for overlap during replacement.
Quota and an offered type do not guarantee spare capacity.

### 2. Configure

Copy `infra/terraform.tfvars.example` to `infra/terraform.tfvars`. Set the account ID and a real alert address.

**Shared accounts:** with `budget_scope = "account"` the budget counts everything in the account, so other workloads can
trigger the alerts. Use `"project"` once the `Project` cost allocation tag is active in Billing. That can take a day or
two after the first tagged resource appears, and untaggable costs are left out.

**State:** to use S3, copy `infra/backend.tf.example` to `backend.tf` and `infra/backend.hcl.example` to `backend.hcl`,
and point them at an existing private, versioned bucket. Then use `init -backend-config=backend.hcl`. Add
`-migrate-state` to move existing local state. State holds your alert address but never the API key.

### 3. Plan, review, apply

```bash
aws-vault exec $AWS_PROFILE -- terraform -chdir=infra init
aws-vault exec $AWS_PROFILE -- terraform -chdir=infra plan -out=deploy.tfplan
aws-vault exec $AWS_PROFILE -- terraform -chdir=infra show deploy.tfplan
aws-vault exec $AWS_PROFILE -- terraform -chdir=infra apply deploy.tfplan
rm infra/deploy.tfplan
```

Applying starts no worker. Then:

1. **Confirm the SNS email.** Controller alerts are not delivered until you do. AWS Budgets emails need no confirmation.
2. Check the four alerts on the budget in the AWS console.
3. Run `status`. The missing-tick alarm may fire once while the first metrics arrive.

### 4. First session

```bash
aws-vault exec $AWS_PROFILE -- python3 scripts/client.py wake
aws-vault exec $AWS_PROFILE -- python3 scripts/client.py tunnel     # leave open
aws-vault exec $AWS_PROFILE -- python3 scripts/client.py smoke      # second terminal
```

The worker downloads a 10 GB image and a 10 GB model on every cold start. Only a passing `smoke` shows that the model
is serving.

## Use the API

```bash
export VLLM_KEY=$(aws-vault exec $AWS_PROFILE -- aws secretsmanager get-secret-value --region eu-west-3 \
  --secret-id "$(terraform -chdir=infra output -raw api_secret_arn)" --query SecretString --output text)
```

With remote state, run the `terraform output` part through `aws-vault` too.

```python
import os
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:18000/v1", api_key=os.environ["VLLM_KEY"], max_retries=0)
reply = client.chat.completions.create(
    model="ministral-8b",
    messages=[{"role": "user", "content": "Reply with the word ready."}],
)
print(reply.choices[0].message.content)
```

The prompt and answer share 8,192 tokens. Keep `max_retries=0` so an interrupted generation is not silently repeated.

## Operate

Run each as `aws-vault exec $AWS_PROFILE -- python3 scripts/client.py <command>`.

| Command | Effect |
| --- | --- |
| `status` | State, workers, idle time, next start and estimated worker cost |
| `wake` | Start a session now, within the allowance |
| `stop` | Stop once no request is running or queued. The next scheduled start still happens. |
| `pause` / `resume` | Block every start, for example over a holiday, then allow them again. `resume` starts nothing. |
| `tunnel` | Wait for a ready worker and forward `127.0.0.1:18000` to it. Never starts one. |
| `smoke` | Check health, key enforcement, chat and streaming through the tunnel |
| `logs` | Follow the vLLM log |

- **Idle stop** happens about 30–32 minutes after the last request. An open tunnel does not count as activity.
- **Race:** a request that arrives between the final idle check and termination fails, and the tunnel closes. Wake again
  and resend it yourself.
- **Spot interruption** can end a stream. The replacement is a full cold start. `tunnel` exits about a minute
  after losing its worker. Rerun it to reach the replacement.
- **Allowance:** 113 worker-hours a month by default, counted from request to termination. When it runs out, starts are
  blocked until the next UTC month and workers stop as soon as they are idle.
- **Never set desired capacity by hand.** The controller owns it.

### Alerts

| Alert | What to do |
| --- | --- |
| Not reporting activity | Idle shutdown is blocked and the worker is billing. Finish your work. `stop` will not act without telemetry, so terminate through teardown or fix the `vllm-activity` service over SSM. |
| Not healthy for 30 minutes | Run `logs`. The worker is kept in case a request is running. |
| No Spot capacity | Try `wake` later, or add `g4dn.xlarge` to `instance_types`. It is cheaper and usually easier to get, with an older 16 GB GPU. |
| Missing tick | The controller is not running. Check its Lambda log and look for running workers. |

### What it cost

Everything billable carries `Project = <name>`, including the state bucket. Billed figures lag by up to a day. Each
Cost Explorer call costs $0.01. `status` gives an immediate estimate instead.

```bash
aws-vault exec $AWS_PROFILE -- aws ce get-cost-and-usage --region us-east-1 --granularity DAILY \
  --time-period Start=2026-12-29,End=2027-01-01 --metrics UnblendedCost --group-by Type=DIMENSION,Key=SERVICE \
  --filter '{"Tags":{"Key":"Project","Values":["ministral-spot"]}}'
```

### Always-on URL

`tunnel` can run as a systemd user service with `Restart=always`, using `--metadata metadata.json`. With `tailscale serve`
in front of it, the address stays the same across workers. **Share only `/v1`**, because vLLM answers some other paths without a key:

```bash
tailscale serve --bg --https=8444 --set-path=/v1 http://127.0.0.1:18000/v1
```

The address stops working when the `aws-vault` session expires and recovers after the next MFA sign-in.

### Change something

Any change to the worker template or `instance_types` replaces a running worker, so check `status` before applying.

Edit `terraform.tfvars`, then plan, review and apply. For anything that affects workers, `pause` first and check that
`status` shows zero, then `resume`.

- **Model:** check the licence, that it is public and ungated, that vLLM supports it and that it fits the GPU (24 GB on `g6`, 16 GB on `g4dn`). Change
  `model_id`, `model_revision`, `served_model_name` and `vllm_extra_args` together. Then `wake` and `smoke`.
- **Two workers:** set `workers = 2` and `allow_expanded_costs = true`. This spends the allowance twice as fast and fills
  an 8 vCPU quota. The tunnel reaches one worker at a time.
- **Rotate the key:** increment `api_key_version`. Running workers keep the old key until replaced, so expect a short
  outage. Check afterwards that the old key is rejected.
- **AMI:** AWS updates the recommended image often, so a later plan may show a launch template change. Set `ami_id` to
  the `resolved_ami_id` output to stop that. After a change, check that the instance refresh completed.
- **Roll back:** restore the previous AMI, image or model revision and apply. Change one layer at a time. Never roll
  back a compromised key.
- **Slow or failed cold start:** check `status` for scaling failures, then ECS stopped-task reasons, then `logs` for
  download, CUDA or memory errors. For host memory try `g6.2xlarge`. For GPU memory lower `max_model_len` or
  `max_num_seqs`.

### Shared HTTPS (optional)

Set `https` and `allow_expanded_costs = true` with an issued certificate in the same region and one client IPv4 address.
It adds about **$26.62 a month** even while asleep. Point a DNS name covered by the certificate at `alb_dns_name` and use
`https://<that name>/v1`. Only `GET /v1/models` and `POST /v1/chat/completions` are forwarded. Set `https = null` to
remove it.

## Operator permissions

Someone who only operates the endpoint does not need Terraform state. Give them this policy and a file made with
`terraform -chdir=infra output -json > metadata.json`, used as `client.py --metadata metadata.json <command>`.
`lambda:InvokeFunction` allows starts and stops, so grant it only to people who may spend money.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": "lambda:InvokeFunction", "Resource": "arn:aws:lambda:REGION:ACCOUNT:function:NAME-controller"},
    {"Effect": "Allow", "Action": "ssm:DescribeInstanceInformation", "Resource": "*"},
    {"Effect": "Allow", "Action": "ssm:StartSession", "Resource": "arn:aws:ssm:REGION::document/AWS-StartPortForwardingSession"},
    {"Effect": "Allow", "Action": "ssm:StartSession", "Resource": "arn:aws:ec2:REGION:ACCOUNT:instance/*",
     "Condition": {"StringEquals": {"ssm:resourceTag/Project": "NAME"}, "BoolIfExists": {"ssm:SessionDocumentAccessCheck": "true"}}},
    {"Effect": "Allow", "Action": ["ssm:TerminateSession", "ssm:ResumeSession"], "Resource": "arn:aws:ssm:*:*:session/${aws:userid}-*"},
    {"Effect": "Allow", "Action": ["logs:FilterLogEvents", "logs:DescribeLogGroups"], "Resource": "arn:aws:logs:REGION:ACCOUNT:log-group:/ecs/NAME/vllm*"},
    {"Effect": "Allow", "Action": "secretsmanager:GetSecretValue", "Resource": "arn:aws:secretsmanager:REGION:ACCOUNT:secret:NAME/vllm-*"}
  ]
}
```

With HTTPS on, `status` also needs `elasticloadbalancing:DescribeTargetHealth`.

## Remove everything

1. `pause`, then wait for `status` to show zero workers. Note the worker-hours if you want a record.
2. Confirm the account and state, then plan and review the removal:

   ```bash
   aws-vault exec $AWS_PROFILE -- terraform -chdir=infra plan -destroy -out=destroy.tfplan
   aws-vault exec $AWS_PROFILE -- terraform -chdir=infra apply destroy.tfplan
   ```

3. Check that instances, volumes, any load balancer, the alarms and the budget are gone.

This deletes the logs and the month's accounting. The API key secret stays recoverable for seven days. Your state bucket,
certificate and DNS records are left alone.

## Report

Every push builds a PDF of the notes. Open the latest [CI run](https://github.com/reaandrew/vllm-aws-spot/actions) and download
`report`. To build it here, commit first and run `scripts/build_pdf.sh`, which needs Docker.

To change what goes in, edit [docs/pdf-order.txt](docs/pdf-order.txt), which lists the Markdown files in order.
