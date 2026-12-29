# Ephemeral plus write-only keeps the key out of state and plans.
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
