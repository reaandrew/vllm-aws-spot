mock_provider "aws" {
  source          = "./tests/mocks"
  override_during = plan
}

variables {
  aws_account_id = "123456789012"
  budget_email   = "operator@example.invalid"
}

run "schedule_disabled" {
  command = plan
  variables {
    schedule_enabled = false
  }
  assert {
    condition     = aws_scheduler_schedule.wake.state == "DISABLED" && aws_scheduler_schedule.tick.state == "ENABLED"
    error_message = "Only the wake may be disabled."
  }
}

run "zero_workers" {
  command = plan
  variables {
    workers = 0
  }
  assert {
    condition     = aws_autoscaling_group.worker.max_size == 1 && aws_scheduler_schedule.wake.state == "DISABLED"
    error_message = "workers = 0 must disable the wake."
  }
}

run "expanded_fleet" {
  command = plan
  variables {
    workers              = 2
    instance_types       = ["g4dn.xlarge", "g6.xlarge", "g6.2xlarge"]
    spot_max_price       = "0.40"
    allow_expanded_costs = true
    ami_id               = "ami-0fedcba9876543210"
  }
  assert {
    condition = (
      aws_autoscaling_group.worker.max_size == 2 &&
      aws_autoscaling_group.worker.desired_capacity == 0 &&
      aws_launch_template.worker.image_id == "ami-0fedcba9876543210" &&
      length(data.aws_ssm_parameter.ecs_gpu_ami) == 0 &&
      output.effective_worker_hours == 73
    )
    error_message = "The expanded fleet is wrong."
  }
}

run "different_model" {
  command = plan
  variables {
    model_id          = "example/Other-7B"
    model_revision    = "0123456789012345678901234567890123456789"
    served_model_name = "other"
    vllm_extra_args   = ["--dtype=half"]
  }
  assert {
    condition = (
      slice(jsondecode(aws_ecs_task_definition.vllm.container_definitions)[0].command, 0, 8) == [
        "example/Other-7B", "--revision", "0123456789012345678901234567890123456789",
        "--tokenizer-revision", "0123456789012345678901234567890123456789", "--dtype=half", "--served-model-name", "other",
      ] &&
      !strcontains(jsonencode(jsondecode(aws_ecs_task_definition.vllm.container_definitions)[0].command), "istral") &&
      strcontains(base64decode(aws_launch_template.worker.user_data), "MODEL_NAME=other")
    )
    error_message = "Changing the model must leave no default model settings."
  }
}

run "guard_model" {
  command = plan
  variables {
    gpu_memory_utilization = 0.75
    guard_model = {
      model_id               = "example/Guard"
      revision               = "0123456789012345678901234567890123456789"
      gpu_memory_utilization = 0.2
    }
  }
  assert {
    condition = (
      jsondecode(aws_ecs_task_definition.vllm.container_definitions)[*].name == ["vllm", "guard"] &&
      jsondecode(aws_ecs_task_definition.vllm.container_definitions)[0].dependsOn[0].containerName == "guard" &&
      jsondecode(aws_ecs_task_definition.vllm.container_definitions)[1].secrets[0].name == "VLLM_API_KEY" &&
      jsondecode(aws_ecs_task_definition.vllm.container_definitions)[1].portMappings[0].hostPort == 8001 &&
      strcontains(base64decode(aws_launch_template.worker.user_data), "--default-runtime nvidia")
    )
    error_message = "The guard model must start first, need the API key and share the GPU."
  }
}

run "budget_project" {
  command = plan
  variables {
    budget_scope = "project"
  }
  assert {
    condition     = one(aws_budgets_budget.monthly.cost_filter).name == "TagKeyValue" && one(aws_budgets_budget.monthly.cost_filter).values == tolist(["user:Project$ministral-spot"])
    error_message = "Project scope needs the tag filter."
  }
}

run "shared_https" {
  command = plan
  variables {
    allow_expanded_costs = true
    https = {
      certificate_arn = "arn:aws:acm:eu-west-3:123456789012:certificate/00000000-0000-0000-0000-000000000000"
      client_ipv4     = "203.0.113.10"
    }
  }
  assert {
    condition = (
      length(aws_lb.api) == 1 && aws_lb.api[0].idle_timeout == 180 && aws_lb.api[0].drop_invalid_header_fields &&
      aws_vpc_security_group_ingress_rule.alb_client[0].cidr_ipv4 == "203.0.113.10/32" &&
      aws_vpc_security_group_ingress_rule.alb_client[0].from_port == 443 &&
      aws_vpc_security_group_ingress_rule.worker_alb[0].cidr_ipv4 == null &&
      aws_vpc_security_group_ingress_rule.worker_alb[0].from_port == 8000
    )
    error_message = "Only the allowed address may reach the load balancer."
  }
  assert {
    condition = (
      aws_lb_listener.https[0].protocol == "HTTPS" &&
      aws_lb_listener.https[0].default_action[0].fixed_response[0].status_code == "404" &&
      length(aws_lb_listener_rule.api) == 2 &&
      aws_lb_target_group.api[0].target_type == "instance" &&
      length(aws_autoscaling_group.worker.target_group_arns) == 1 &&
      length(aws_ecs_service.vllm.load_balancer) == 0 &&
      output.alb_monthly_usd == 26.62
    )
    error_message = "Listener, rules or registration are wrong."
  }
}
