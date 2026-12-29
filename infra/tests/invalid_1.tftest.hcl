mock_provider "aws" {
  source          = "./tests/mocks"
  override_during = plan
}

variables {
  aws_account_id = "123456789012"
  budget_email   = "operator@example.invalid"
}

run "account_id" {
  command = plan
  variables {
    aws_account_id = "1234"
  }
  expect_failures = [var.aws_account_id]
}

run "unsupported_size" {
  command = plan
  variables {
    instance_types = ["g5.xlarge"]
  }
  expect_failures = [var.instance_types]
}

run "two_workers_without_opt_in" {
  command = plan
  variables {
    workers = 2
  }
  expect_failures = [var.workers]
}

run "price_without_opt_in" {
  command = plan
  variables {
    spot_max_price = "0.26"
  }
  expect_failures = [var.spot_max_price]
}

run "model_revision" {
  command = plan
  variables {
    model_revision = "main"
  }
  expect_failures = [var.model_revision]
}

run "flag_equals_form" {
  command = plan
  variables {
    vllm_extra_args = ["--max_model_len=9"]
  }
  expect_failures = [aws_ecs_task_definition.vllm]
}

run "flag_duplicate" {
  command = plan
  variables {
    vllm_extra_args = ["--dtype", "half", "--dtype=auto"]
  }
  expect_failures = [aws_ecs_task_definition.vllm]
}

run "thresholds_order" {
  command = plan
  variables {
    actual_alerts_usd = [30, 25, 35]
  }
  expect_failures = [var.actual_alerts_usd]
}

run "repeating_schedule" {
  command = plan
  variables {
    startup_cron = "cron(0 9,17 ? * MON-FRI *)"
  }
  expect_failures = [var.startup_cron]
}

run "zero_timeout" {
  command = plan
  variables {
    idle_timeout_minutes = 0
  }
  expect_failures = [var.idle_timeout_minutes]
}

run "https_without_opt_in" {
  command = plan
  variables {
    https = { certificate_arn = "arn:aws:acm:eu-west-3:123456789012:certificate/00000000-0000-0000-0000-000000000000", client_ipv4 = "203.0.113.10" }
  }
  expect_failures = [var.https]
}

run "client_cidr" {
  command = plan
  variables {
    allow_expanded_costs = true
    https                = { certificate_arn = "arn:aws:acm:eu-west-3:123456789012:certificate/00000000-0000-0000-0000-000000000000", client_ipv4 = "203.0.113.0/24" }
  }
  expect_failures = [var.https]
}
