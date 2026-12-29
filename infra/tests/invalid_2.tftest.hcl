mock_provider "aws" {
  source          = "./tests/mocks"
  override_during = plan
}

variables {
  aws_account_id = "123456789012"
  budget_email   = "operator@example.invalid"
}

run "duplicate_zones" {
  command = plan
  variables {
    availability_zones = ["eu-west-3b", "eu-west-3b"]
  }
  expect_failures = [var.availability_zones]
}

run "larger_size_without_opt_in" {
  command = plan
  variables {
    instance_types = ["g6.2xlarge"]
  }
  expect_failures = [var.instance_types]
}

run "price_format" {
  command = plan
  variables {
    spot_max_price = "0.12345"
  }
  expect_failures = [var.spot_max_price]
}

run "gpu_memory" {
  command = plan
  variables {
    gpu_memory_utilization = 1
  }
  expect_failures = [var.gpu_memory_utilization]
}

run "floating_image" {
  command = plan
  variables {
    vllm_image = "vllm/vllm-openai:latest"
  }
  expect_failures = [var.vllm_image]
}

run "flag_abbreviated" {
  command = plan
  variables {
    vllm_extra_args = ["--trust-remote"]
  }
  expect_failures = [aws_ecs_task_definition.vllm]
}

run "flag_joined" {
  command = plan
  variables {
    vllm_extra_args = ["--dtype half"]
  }
  expect_failures = [var.vllm_extra_args]
}

run "thresholds_final" {
  command = plan
  variables {
    actual_alerts_usd = [25, 30, 34]
  }
  expect_failures = [var.actual_alerts_usd]
}

run "cron_day_fields" {
  command = plan
  variables {
    startup_cron = "cron(0 9 * * MON-FRI *)"
  }
  expect_failures = [var.startup_cron]
}

run "reserve" {
  command = plan
  variables {
    reserve_usd = 35
  }
  expect_failures = [var.reserve_usd]
}

run "certificate_region" {
  command = plan
  variables {
    allow_expanded_costs = true
    https                = { certificate_arn = "arn:aws:acm:us-east-1:123456789012:certificate/00000000-0000-0000-0000-000000000000", client_ipv4 = "203.0.113.10" }
  }
  expect_failures = [var.https]
}

run "client_missing" {
  command = plan
  variables {
    allow_expanded_costs = true
    https                = { certificate_arn = "arn:aws:acm:eu-west-3:123456789012:certificate/00000000-0000-0000-0000-000000000000", client_ipv4 = null }
  }
  expect_failures = [var.https]
}

run "guard_memory" {
  command = plan
  variables {
    guard_model = {
      model_id               = "example/Guard"
      revision               = "0123456789012345678901234567890123456789"
      gpu_memory_utilization = 0.2
    }
  }
  expect_failures = [var.guard_model]
}
