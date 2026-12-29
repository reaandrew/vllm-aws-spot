mock_provider "aws" {
  source          = "./tests/mocks"
  override_during = plan
}

variables {
  aws_account_id = "123456789012"
  budget_email   = "operator@example.invalid"
}

run "wrong_region" {
  command = plan
  variables {
    region = "eu-west-1"
  }
  expect_failures = [var.availability_zones]
}

run "worker_count" {
  command = plan
  variables {
    workers              = 3
    allow_expanded_costs = true
  }
  expect_failures = [var.workers]
}

run "price_zero" {
  command = plan
  variables {
    spot_max_price = "0"
  }
  expect_failures = [var.spot_max_price]
}

run "model_id" {
  command = plan
  variables {
    model_id = "no-owner"
  }
  expect_failures = [var.model_id]
}

run "flag_api_key" {
  command = plan
  variables {
    vllm_extra_args = ["--api-key", "x"]
  }
  expect_failures = [aws_ecs_task_definition.vllm]
}

run "flag_config_file" {
  command = plan
  variables {
    vllm_extra_args = ["--config", "x.yaml"]
  }
  expect_failures = [aws_ecs_task_definition.vllm]
}

run "missing_email" {
  command = plan
  variables {
    budget_email = ""
  }
  expect_failures = [var.budget_email]
}

run "rate_schedule" {
  command = plan
  variables {
    startup_cron = "rate(1 day)"
  }
  expect_failures = [var.startup_cron]
}

run "timezone" {
  command = plan
  variables {
    schedule_timezone = "London time"
  }
  expect_failures = [var.schedule_timezone]
}

run "no_headroom" {
  command = plan
  variables {
    reserve_usd = 34.9
  }
  expect_failures = [aws_lambda_function.controller]
}

run "certificate_account" {
  command = plan
  variables {
    allow_expanded_costs = true
    https                = { certificate_arn = "arn:aws:acm:eu-west-3:999999999999:certificate/00000000-0000-0000-0000-000000000000", client_ipv4 = "203.0.113.10" }
  }
  expect_failures = [var.https]
}
