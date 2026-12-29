locals {
  tags = merge(var.tags, { Project = var.name, ManagedBy = "terraform" })

  cluster_name    = var.name
  service_name    = "${var.name}-vllm"
  asg_name        = "${var.name}-workers"
  controller_name = "${var.name}-controller"
  log_group_name  = "/ecs/${var.name}/vllm"

  hourly_rate_usd        = tonumber(var.spot_max_price) + var.ipv4_hourly_usd + var.root_volume_gib * var.gp3_gib_month_usd / 730
  effective_worker_hours = min(var.monthly_worker_hours, floor((var.monthly_budget_usd - var.reserve_usd) / local.hourly_rate_usd))
  planned_monthly_usd    = local.effective_worker_hours * local.hourly_rate_usd + var.reserve_usd
  # Two-zone ALB in Paris before traffic, charged even while workers sleep.
  alb_monthly_usd = var.https == null ? 0 : 26.62

  ami_id = var.ami_id != null ? var.ami_id : data.aws_ssm_parameter.ecs_gpu_ami[0].insecure_value

  extra_flags = [
    for a in var.vllm_extra_args : replace(split(".", split("=", a)[0])[0], "_", "-") if startswith(a, "-")
  ]
  reserved_flags = [
    "--api-key", "--trust-remote-code", "--config", "--model", "--model-tag",
    "--revision", "--tokenizer-revision", "--served-model-name", "--host", "--port",
    "--max-model-len", "--max-num-seqs", "--gpu-memory-utilization",
    "--enforce-eager", "--no-enforce-eager",
    "--enable-log-requests", "--disable-log-requests", "--no-enable-log-requests",
    "--enable-log-outputs", "--disable-log-outputs", "--no-enable-log-outputs",
  ]

  vllm_args = concat(
    [
      var.model_id,
      "--revision", var.model_revision,
      "--tokenizer-revision", var.model_revision,
    ],
    var.vllm_extra_args,
    [
      "--served-model-name", var.served_model_name,
      "--host", "0.0.0.0",
      "--port", "8000",
      "--max-model-len", tostring(var.max_model_len),
      "--max-num-seqs", tostring(var.max_num_seqs),
      "--gpu-memory-utilization", tostring(var.gpu_memory_utilization),
      "--enforce-eager",
      "--disable-log-requests",
      "--disable-log-outputs",
    ],
  )
}
