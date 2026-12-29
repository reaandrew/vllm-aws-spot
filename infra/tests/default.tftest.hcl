mock_provider "aws" {
  source          = "./tests/mocks"
  override_during = plan
}

variables {
  aws_account_id = "123456789012"
  budget_email   = "operator@example.invalid"
}

run "default" {
  command = plan

  assert {
    condition = (
      aws_autoscaling_group.worker.min_size == 0 &&
      aws_autoscaling_group.worker.desired_capacity == 0 &&
      aws_autoscaling_group.worker.max_size == 1 &&
      aws_autoscaling_group.worker.capacity_rebalance &&
      aws_lambda_function.controller.environment[0].variables.WORKERS == "1"
    )
    error_message = "The group must start at zero with a wake target of one."
  }
  assert {
    condition = (
      one(aws_autoscaling_group.worker.mixed_instances_policy[0].instances_distribution).on_demand_base_capacity == 0 &&
      one(aws_autoscaling_group.worker.mixed_instances_policy[0].instances_distribution).on_demand_percentage_above_base_capacity == 0 &&
      one(aws_autoscaling_group.worker.mixed_instances_policy[0].instances_distribution).spot_max_price == "0.25" &&
      one(aws_autoscaling_group.worker.mixed_instances_policy[0].launch_template).override[0].instance_type == "g6.xlarge" &&
      length(one(aws_autoscaling_group.worker.mixed_instances_policy[0].launch_template).override) == 1
    )
    error_message = "Capacity must be all Spot g6.xlarge at the $0.25 ceiling."
  }
  assert {
    condition     = toset(aws_subnet.public[*].availability_zone) == toset(["eu-west-3b", "eu-west-3c"])
    error_message = "Workers need both eligible zones."
  }
  assert {
    condition = (
      aws_launch_template.worker.image_id == "ami-0123456789abcdef0" &&
      aws_launch_template.worker.metadata_options[0].http_tokens == "required" &&
      aws_launch_template.worker.metadata_options[0].http_put_response_hop_limit == 1 &&
      length(aws_launch_template.worker.instance_market_options) == 0 &&
      length(aws_launch_template.worker.block_device_mappings) == 1 &&
      aws_launch_template.worker.block_device_mappings[0].device_name == "/dev/xvda" &&
      aws_launch_template.worker.block_device_mappings[0].ebs[0].encrypted == "true" &&
      aws_launch_template.worker.block_device_mappings[0].ebs[0].delete_on_termination == "true" &&
      aws_launch_template.worker.block_device_mappings[0].ebs[0].volume_size == 100
    )
    error_message = "The worker must use IMDSv2 and one disposable encrypted root disk."
  }
  assert {
    condition     = length(base64decode(aws_launch_template.worker.user_data)) < 16384
    error_message = "User data exceeds the EC2 limit."
  }
  assert {
    condition = (
      length(aws_lb.api) + length(aws_lb_target_group.api) + length(aws_vpc_security_group_ingress_rule.worker_alb) == 0 &&
      length(aws_autoscaling_group.worker.target_group_arns) == 0 &&
      aws_vpc_security_group_egress_rule.worker_https.from_port == 443
    )
    error_message = "The default plan must have no load balancer and no inbound rule."
  }
  assert {
    condition = (
      aws_scheduler_schedule.wake.state == "ENABLED" &&
      aws_scheduler_schedule.wake.schedule_expression == "cron(0 9 ? * MON-FRI *)" &&
      aws_scheduler_schedule.wake.schedule_expression_timezone == "Europe/London" &&
      jsondecode(aws_scheduler_schedule.wake.target[0].input).scheduled_time == "<aws.scheduler.scheduled-time>" &&
      aws_scheduler_schedule.tick.schedule_expression == "rate(1 minute)"
    )
    error_message = "Unexpected schedules."
  }
  assert {
    condition = (
      output.effective_worker_hours == 113 &&
      format("%.2f", output.planned_monthly_usd) == "34.75" &&
      output.alb_monthly_usd == 0 && output.alb_dns_name == null
    )
    error_message = "The cost model should give 113 hours and $34.75."
  }
}

run "task" {
  command = plan

  assert {
    condition = (
      aws_ecs_service.vllm.scheduling_strategy == "DAEMON" &&
      aws_ecs_service.vllm.launch_type == "EC2" &&
      aws_ecs_service.vllm.deployment_minimum_healthy_percent == 0 &&
      aws_ecs_service.vllm.deployment_maximum_percent == 100 &&
      length(aws_ecs_service.vllm.load_balancer) == 0 &&
      aws_ecs_task_definition.vllm.network_mode == "bridge" &&
      aws_ecs_task_definition.vllm.task_role_arn == null
    )
    error_message = "The service must be an EC2 daemon with no task role."
  }
  assert {
    condition = (
      jsondecode(aws_ecs_task_definition.vllm.container_definitions)[0].command == [
        "mistralai/Ministral-3-8B-Instruct-2512",
        "--revision", "d2ff65a33fc5f72d77a65a2bc366feefd44ca320",
        "--tokenizer-revision", "d2ff65a33fc5f72d77a65a2bc366feefd44ca320", # gitleaks:allow (public model version)
        "--tokenizer-mode", "mistral", "--config-format", "mistral", "--load-format", "mistral", "--language-model-only",
        "--served-model-name", "ministral-8b", "--host", "0.0.0.0", "--port", "8000",
        "--max-model-len", "8192", "--max-num-seqs", "4", "--gpu-memory-utilization", "0.9",
        "--enforce-eager", "--disable-log-requests", "--disable-log-outputs",
      ]
    )
    error_message = "Unexpected vLLM arguments."
  }
  assert {
    condition = alltrue([for c in jsondecode(aws_ecs_task_definition.vllm.container_definitions) : (
      c.resourceRequirements == [{ type = "GPU", value = "1" }] &&
      c.portMappings == [{ containerPort = 8000, hostPort = 8000, protocol = "tcp" }] &&
      c.secrets == [{ name = "VLLM_API_KEY", valueFrom = "arn:aws:secretsmanager:eu-west-3:123456789012:secret:ministral-spot/vllm-abc" }] &&
      c.user == "2000:0" && c.memoryReservation == 10240 && c.stopTimeout == 60 &&
      strcontains(c.healthCheck.command[3], "/health") && c.healthCheck.startPeriod == 300 &&
      !anytrue([for e in c.environment : e.name == "VLLM_API_KEY"])
    )])
    error_message = "GPU, port, secret reference or health probe is wrong."
  }
  assert {
    condition = (
      jsondecode(aws_iam_role_policy.execution.policy).Statement[0].Resource == aws_secretsmanager_secret.api.arn &&
      jsondecode(aws_iam_role_policy.worker_heartbeat.policy).Statement[0].Action == "dynamodb:PutItem" &&
      jsondecode(aws_iam_role_policy.worker_heartbeat.policy).Statement[0].Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"] == ["worker#*"]
    )
    error_message = "Execution or worker permissions are too broad."
  }
  assert {
    condition = alltrue([for s in jsondecode(aws_iam_role_policy.controller.policy).Statement :
      s.Resource == aws_autoscaling_group.worker.arn if strcontains(jsonencode(s.Action), "autoscaling:Set")
    ])
    error_message = "Scaling must be limited to this group."
  }
}

run "tags" {
  command = plan
  assert {
    condition = (
      length(jsondecode(aws_ecs_task_definition.vllm.container_definitions)) == 1 &&
      !strcontains(base64decode(aws_launch_template.worker.user_data), "default-runtime")
    )
    error_message = "The default has no guard model."
  }
  assert {
    condition     = length([for t in aws_autoscaling_group.worker.tag : t if t.key == "Project" && t.value == "ministral-spot"]) == 1
    error_message = "The group needs the Project tag for cost reports."
  }
  assert {
    condition     = length([for s in aws_launch_template.worker.tag_specifications : s if s.tags["Project"] == "ministral-spot"]) == 3
    error_message = "Workers, disks and network interfaces need the Project tag for cost reports."
  }
}

run "budget_account" {
  command = plan
  assert {
    condition = (
      aws_budgets_budget.monthly.limit_amount == "35" &&
      length(aws_budgets_budget.monthly.cost_filter) == 0 &&
      toset([for n in aws_budgets_budget.monthly.notification : "${n.notification_type}:${n.threshold}"]) == toset(["ACTUAL:25", "ACTUAL:30", "ACTUAL:35", "FORECASTED:35"]) &&
      alltrue([for n in aws_budgets_budget.monthly.notification : n.subscriber_email_addresses == toset(["operator@example.invalid"])])
    )
    error_message = "Expected three actual alerts and one forecast alert by email."
  }
}
