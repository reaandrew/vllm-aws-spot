resource "aws_budgets_budget" "monthly" {
  name         = "${var.name}-monthly"
  budget_type  = "COST"
  time_unit    = "MONTHLY"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"

  dynamic "cost_filter" {
    for_each = var.budget_scope == "project" ? [1] : []
    content {
      name   = "TagKeyValue"
      values = [format("user:Project$%s", var.name)]
    }
  }

  dynamic "notification" {
    for_each = concat(
      [for usd in var.actual_alerts_usd : { type = "ACTUAL", usd = usd }],
      [{ type = "FORECASTED", usd = var.monthly_budget_usd }],
    )
    content {
      comparison_operator        = "GREATER_THAN"
      threshold_type             = "ABSOLUTE_VALUE"
      notification_type          = notification.value.type
      threshold                  = notification.value.usd
      subscriber_email_addresses = [var.budget_email]
    }
  }
}
