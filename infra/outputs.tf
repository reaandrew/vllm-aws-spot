output "region" { value = var.region }
output "asg_name" { value = local.asg_name }
output "cluster_name" { value = local.cluster_name }
output "service_name" { value = local.service_name }
output "log_group_name" { value = local.log_group_name }
output "api_secret_arn" { value = aws_secretsmanager_secret.api.arn }
output "model_id" { value = var.model_id }
output "served_model_name" { value = var.served_model_name }
output "worker_security_group_id" { value = aws_security_group.worker.id }
output "resolved_ami_id" { value = local.ami_id }
output "local_base_url" { value = "http://127.0.0.1:18000/v1" }

output "alb_dns_name" { value = one(aws_lb.api[*].dns_name) }
output "alb_zone_id" { value = one(aws_lb.api[*].zone_id) }
output "target_group_arn" { value = one(aws_lb_target_group.api[*].arn) }

output "controller_name" { value = local.controller_name }
output "wake_schedule_name" { value = aws_scheduler_schedule.wake.name }
output "budget_name" { value = aws_budgets_budget.monthly.name }
output "budget_scope" {
  description = "account includes every other workload in the AWS account."
  value       = var.budget_scope
}
output "hourly_rate_usd" { value = local.hourly_rate_usd }
output "effective_worker_hours" { value = local.effective_worker_hours }
output "planned_monthly_usd" {
  description = "Worker cost at the Spot ceiling plus the reserve. Excludes alb_monthly_usd."
  value       = local.planned_monthly_usd
}
output "alb_monthly_usd" { value = local.alb_monthly_usd }
