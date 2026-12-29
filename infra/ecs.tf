resource "aws_cloudwatch_log_group" "vllm" {
  name              = local.log_group_name
  retention_in_days = 7
}

resource "aws_ecs_cluster" "main" {
  name = local.cluster_name
}

locals {
  guard_containers = [for guard in var.guard_model[*] : {
    name              = "guard"
    image             = var.vllm_image
    essential         = true
    user              = "2000:0"
    cpu               = 512
    memoryReservation = 2048
    portMappings = [
      { containerPort = 8001, hostPort = 8001, protocol = "tcp" },
    ]
    entryPoint = ["vllm", "serve"]
    command = [
      guard.model_id,
      "--revision", guard.revision,
      "--tokenizer-revision", guard.revision,
      "--served-model-name", "guard",
      "--host", "0.0.0.0",
      "--port", "8001",
      "--max-model-len", tostring(guard.max_model_len),
      "--max-num-seqs", tostring(var.max_num_seqs),
      "--gpu-memory-utilization", tostring(guard.gpu_memory_utilization),
      "--enforce-eager",
      "--disable-log-requests",
      "--disable-log-outputs",
    ]
    environment = [for k, v in {
      API_KEY_VERSION            = tostring(var.api_key_version)
      HOME                       = "/home/vllm"
      HF_HOME                    = "/home/vllm/.cache/huggingface"
      HF_HUB_DISABLE_TELEMETRY   = "1"
      NVIDIA_DRIVER_CAPABILITIES = "compute,utility"
      # ECS gives a GPU to one container only. This one shares it through Docker's default runtime.
      NVIDIA_VISIBLE_DEVICES = "all"
      OMP_NUM_THREADS        = "2"
      VLLM_NO_USAGE_STATS    = "1"
    } : { name = k, value = v }]
    secrets = [
      { name = "VLLM_API_KEY", valueFrom = aws_secretsmanager_secret.api.arn },
    ]
    healthCheck = {
      command = [
        "CMD", "python3", "-c",
        "import urllib.request as u; assert u.urlopen('http://127.0.0.1:8001/health', timeout=6).status == 200",
      ]
      interval    = 30
      timeout     = 8
      retries     = 5
      startPeriod = 300
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.vllm.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "guard"
      }
    }
  }]
}

resource "aws_ecs_task_definition" "vllm" {
  family                   = local.service_name
  requires_compatibilities = ["EC2"]
  network_mode             = "bridge"
  execution_role_arn       = aws_iam_role.execution.arn

  container_definitions = jsonencode(concat([merge({
    name              = "vllm"
    image             = var.vllm_image
    essential         = true
    user              = "2000:0"
    cpu               = 2048
    memoryReservation = 10240
    linuxParameters   = { sharedMemorySize = 2048 }
    resourceRequirements = [
      { type = "GPU", value = "1" },
    ]
    portMappings = [
      { containerPort = 8000, hostPort = 8000, protocol = "tcp" },
    ]
    entryPoint = ["vllm", "serve"]
    command    = local.vllm_args
    environment = [for k, v in {
      # Non-secret marker. A new value forces a task revision after key rotation.
      API_KEY_VERSION                  = tostring(var.api_key_version)
      HOME                             = "/home/vllm"
      HF_HOME                          = "/home/vllm/.cache/huggingface"
      HF_HUB_DISABLE_TELEMETRY         = "1"
      HF_HUB_DOWNLOAD_TIMEOUT          = "120"
      HF_XET_NUM_CONCURRENT_RANGE_GETS = "4"
      NVIDIA_DRIVER_CAPABILITIES       = "compute,utility"
      OMP_NUM_THREADS                  = "2"
      VLLM_NO_USAGE_STATS              = "1"
    } : { name = k, value = v }]
    secrets = [
      { name = "VLLM_API_KEY", valueFrom = aws_secretsmanager_secret.api.arn },
    ]
    healthCheck = {
      command = [
        "CMD", "python3", "-c",
        "import urllib.request as u; assert u.urlopen('http://127.0.0.1:8000/health', timeout=6).status == 200",
      ]
      interval    = 30
      timeout     = 8
      retries     = 5
      startPeriod = 300
    }
    stopTimeout = 60
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.vllm.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "inference"
      }
    }
    },
    # The guard starts first, so the two models do not measure free GPU memory at the same time.
    [for guard in var.guard_model[*] : { dependsOn = [{ containerName = "guard", condition = "HEALTHY" }] }]...
  )], local.guard_containers))

  lifecycle {
    precondition {
      # Prefix matching, because argparse also accepts abbreviated flags.
      condition = alltrue([
        for flag in local.extra_flags : !anytrue([for r in local.reserved_flags : startswith(r, flag)])
      ])
      error_message = "vllm_extra_args may not contain credentials, remote code, a config file or flags this configuration sets."
    }
    precondition {
      condition     = length(distinct(local.extra_flags)) == length(local.extra_flags)
      error_message = "vllm_extra_args may not repeat a flag."
    }
  }
}

resource "aws_ecs_service" "vllm" {
  name                               = local.service_name
  cluster                            = aws_ecs_cluster.main.id
  task_definition                    = aws_ecs_task_definition.vllm.arn
  launch_type                        = "EC2"
  scheduling_strategy                = "DAEMON"
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100
  health_check_grace_period_seconds  = 1200
  availability_zone_rebalancing      = "DISABLED"
  enable_ecs_managed_tags            = true
  propagate_tags                     = "SERVICE"

  depends_on = [
    aws_secretsmanager_secret_version.api,
    aws_iam_role_policy.execution,
  ]
}
