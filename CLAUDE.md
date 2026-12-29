# vLLM on AWS Spot

A personal vLLM endpoint on one GPU Spot worker in Paris, with scheduled starts, idle shutdown and a monthly
worker-hour allowance. Full requirements: [vllm-terraform-spec.md](vllm-terraform-spec.md). Operation: [README.md](README.md).

## Rules

- Make no AWS call and deploy nothing unless the operator asks for it. Tests never touch AWS.
- Only `automation/controller.py` sets the group's desired capacity. Never set it by hand or in Terraform.
- Run AWS commands through `aws-vault exec $AWS_PROFILE -- <command>`.
- Never put the API key in state, outputs, logs, task JSON or command arguments.
- `automation/activity.py` runs on the worker's Python 3.9. The controller runs on Python 3.13.
- Commit only when asked. Never use `--no-verify`.

## Local checks

```bash
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra init -backend=false -input=false
terraform -chdir=infra validate
terraform -chdir=infra test -var-file=terraform.tfvars.example
uvx coverage run --source=automation,scripts -m unittest discover -s tests
uvx coverage report --fail-under=70
```
