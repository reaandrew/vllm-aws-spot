# Controller state and worker heartbeats. Destroying it loses the month's accounting.
resource "aws_dynamodb_table" "state" {
  name         = local.controller_name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"

  attribute {
    name = "pk"
    type = "S"
  }
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
}

resource "aws_sns_topic" "alerts" {
  name = "${var.name}-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.budget_email
}

data "archive_file" "controller" {
  type        = "zip"
  source_file = "${path.module}/../automation/controller.py"
  output_path = "${path.module}/.build/controller.zip"
}

resource "aws_cloudwatch_log_group" "controller" {
  name              = "/aws/lambda/${local.controller_name}"
  retention_in_days = 14
}

resource "aws_iam_role" "controller" {
  name = local.controller_name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "controller" {
  name = "controller"
  role = aws_iam_role.controller.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ScaleThisGroup"
        Effect   = "Allow"
        Action   = "autoscaling:SetDesiredCapacity"
        Resource = aws_autoscaling_group.worker.arn
      },
      {
        # These read APIs do not support resource-level permissions.
        Sid    = "DescribeScaling"
        Effect = "Allow"
        Action = [
          "autoscaling:DescribeAutoScalingGroups",
          "autoscaling:DescribeInstanceRefreshes",
          "autoscaling:DescribeScalingActivities",
        ]
        Resource = "*"
      },
      {
        Sid    = "ReadThisCluster"
        Effect = "Allow"
        Action = [
          "ecs:DescribeContainerInstances",
          "ecs:DescribeServices",
          "ecs:DescribeTasks",
          "ecs:ListTasks",
        ]
        Resource  = "*"
        Condition = { ArnEquals = { "ecs:cluster" = aws_ecs_cluster.main.arn } }
      },
      {
        Sid      = "ListThisCluster"
        Effect   = "Allow"
        Action   = "ecs:ListContainerInstances"
        Resource = aws_ecs_cluster.main.arn
      },
      {
        Sid      = "State"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
        Resource = aws_dynamodb_table.state.arn
      },
      {
        Sid      = "Alert"
        Effect   = "Allow"
        Action   = "sns:Publish"
        Resource = aws_sns_topic.alerts.arn
      },
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.controller.arn}:*"
      },
    ]
  })
}

resource "aws_lambda_function" "controller" {
  function_name    = local.controller_name
  role             = aws_iam_role.controller.arn
  runtime          = "python3.13"
  handler          = "controller.handler"
  filename         = data.archive_file.controller.output_path
  source_code_hash = data.archive_file.controller.output_base64sha256
  memory_size      = 256
  timeout          = 90

  environment {
    variables = {
      NAME              = var.name
      ASG_NAME          = local.asg_name
      CLUSTER           = local.cluster_name
      SERVICE           = local.service_name
      TABLE_NAME        = local.controller_name
      TOPIC_ARN         = aws_sns_topic.alerts.arn
      WORKERS           = tostring(var.workers)
      IDLE_SECONDS      = tostring(var.idle_timeout_minutes * 60)
      LIMIT_SECONDS     = tostring(local.effective_worker_hours * 3600)
      HOURLY_RATE       = tostring(local.hourly_rate_usd)
      STARTUP_CRON      = var.startup_cron
      SCHEDULE_TIMEZONE = var.schedule_timezone
      SCHEDULE_ENABLED  = tostring(var.schedule_enabled && var.workers > 0)
    }
  }

  lifecycle {
    precondition {
      condition     = local.effective_worker_hours >= 1
      error_message = "The budget leaves no whole worker-hour after the reserve."
    }
  }

  depends_on = [aws_cloudwatch_log_group.controller, aws_iam_role_policy.controller]
}

# Matches the five-minute validity window for a scheduled start.
resource "aws_lambda_function_event_invoke_config" "controller" {
  function_name                = aws_lambda_function.controller.function_name
  maximum_event_age_in_seconds = 300
  maximum_retry_attempts       = 2
}

resource "aws_scheduler_schedule_group" "main" {
  name = var.name
}

resource "aws_iam_role" "scheduler" {
  name = "${var.name}-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "scheduler.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = {
          "aws:SourceAccount" = var.aws_account_id
          "aws:SourceArn"     = "arn:aws:scheduler:${var.region}:${var.aws_account_id}:schedule-group/${var.name}"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  name = "invoke-controller"
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = aws_lambda_function.controller.arn
    }]
  })
}

resource "aws_scheduler_schedule" "tick" {
  name                = "${var.name}-tick"
  group_name          = aws_scheduler_schedule_group.main.name
  schedule_expression = "rate(1 minute)"
  state               = "ENABLED"

  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_lambda_function.controller.arn
    role_arn = aws_iam_role.scheduler.arn
    # Not jsonencode, which would escape the angle brackets.
    input = "{\"action\":\"tick\",\"scheduled_time\":\"<aws.scheduler.scheduled-time>\"}"
    retry_policy {
      maximum_event_age_in_seconds = 60
      maximum_retry_attempts       = 1
    }
  }
  depends_on = [aws_iam_role_policy.scheduler, aws_lambda_function_event_invoke_config.controller]
}

resource "aws_scheduler_schedule" "wake" {
  name                         = "${var.name}-wake"
  group_name                   = aws_scheduler_schedule_group.main.name
  schedule_expression          = var.startup_cron
  schedule_expression_timezone = var.schedule_timezone
  state                        = var.schedule_enabled && var.workers > 0 ? "ENABLED" : "DISABLED"

  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = aws_lambda_function.controller.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = "{\"action\":\"scheduled_wake\",\"scheduled_time\":\"<aws.scheduler.scheduled-time>\"}"
    retry_policy {
      maximum_event_age_in_seconds = 300
      maximum_retry_attempts       = 2
    }
  }

  # No start until accounting, alerting and the budget exist.
  depends_on = [
    aws_iam_role_policy.scheduler,
    aws_iam_role_policy.controller,
    aws_lambda_function_event_invoke_config.controller,
    aws_scheduler_schedule.tick,
    aws_budgets_budget.monthly,
    aws_sns_topic_subscription.email,
    aws_cloudwatch_metric_alarm.missing_tick,
    aws_ecs_service.vllm,
  ]
}

resource "aws_cloudwatch_log_metric_filter" "tick" {
  name           = "${var.name}-tick"
  log_group_name = aws_cloudwatch_log_group.controller.name
  pattern        = "TICK_OK"

  metric_transformation {
    name      = "${var.name}-tick"
    namespace = "VllmController"
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "missing_tick" {
  alarm_name          = "${var.name}-missing-tick"
  alarm_description   = "The cost controller has not completed a cycle for three minutes. Workers may be running unsupervised."
  namespace           = "VllmController"
  metric_name         = aws_cloudwatch_log_metric_filter.tick.metric_transformation[0].name
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 3
  datapoints_to_alarm = 3
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "controller_errors" {
  alarm_name          = "${var.name}-controller-errors"
  alarm_description   = "The cost controller Lambda is failing."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.controller.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}
