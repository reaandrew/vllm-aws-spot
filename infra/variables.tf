variable "aws_account_id" {
  description = "The only AWS account this configuration may touch."
  type        = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be exactly 12 digits."
  }
}

variable "region" {
  type    = string
  default = "eu-west-3"
  validation {
    condition     = can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]$", var.region))
    error_message = "region must be an AWS region name."
  }
}

variable "name" {
  description = "Prefix for resource names and the Project tag."
  type        = string
  default     = "ministral-spot"
  validation {
    # 24 characters leaves room for suffixes within the 32-character ALB limit.
    condition     = can(regex("^[a-z]([a-z0-9-]{0,22}[a-z0-9])?$", var.name))
    error_message = "name must be 1-24 lowercase letters, digits or hyphens, starting with a letter."
  }
}

variable "availability_zones" {
  type    = list(string)
  default = ["eu-west-3b", "eu-west-3c"]
  validation {
    condition = (
      length(var.availability_zones) == 2 &&
      length(distinct(var.availability_zones)) == 2 &&
      alltrue([for z in var.availability_zones : can(regex("^${var.region}[a-z]$", z))])
    )
    error_message = "availability_zones must be two distinct standard zones in the selected region."
  }
}

variable "workers" {
  description = "Target worker count when awake. Live desired capacity belongs to the controller."
  type        = number
  default     = 1
  validation {
    condition     = contains([0, 1, 2], var.workers)
    error_message = "workers must be 0, 1 or 2."
  }
  validation {
    condition     = var.workers < 2 || var.allow_expanded_costs
    error_message = "Two workers need allow_expanded_costs = true."
  }
}

variable "instance_types" {
  type    = list(string)
  default = ["g6.xlarge"]
  validation {
    condition = (
      length(var.instance_types) > 0 &&
      length(distinct(var.instance_types)) == length(var.instance_types) &&
      alltrue([for t in var.instance_types : contains(["g4dn.xlarge", "g4dn.2xlarge", "g6.xlarge", "g6.2xlarge", "g6.4xlarge"], t)])
    )
    error_message = "instance_types must be a nonempty, unique subset of g4dn.xlarge, g4dn.2xlarge, g6.xlarge, g6.2xlarge and g6.4xlarge."
  }
  validation {
    condition     = alltrue([for t in var.instance_types : endswith(t, ".xlarge")]) || var.allow_expanded_costs
    error_message = "Types larger than xlarge need allow_expanded_costs = true."
  }
}

variable "spot_max_price" {
  description = "Spot ceiling in USD per instance-hour."
  type        = string
  default     = "0.25"
  validation {
    condition     = can(regex("^[0-9]+(\\.[0-9]{1,4})?$", var.spot_max_price)) && try(tonumber(var.spot_max_price) > 0, false)
    error_message = "spot_max_price must be a positive decimal with up to four fractional digits."
  }
  validation {
    condition     = try(tonumber(var.spot_max_price) <= 0.25, true) || var.allow_expanded_costs
    error_message = "A Spot ceiling above 0.25 needs allow_expanded_costs = true."
  }
}

variable "allow_expanded_costs" {
  description = "Acknowledges higher cost from HTTPS, two workers, larger types or a higher Spot ceiling."
  type        = bool
  default     = false
}

variable "schedule_enabled" {
  description = "Enables only the scheduled wake. The accounting tick always runs."
  type        = bool
  default     = true
}

variable "startup_cron" {
  type    = string
  default = "cron(0 9 ? * MON-FRI *)"
  validation {
    # A single minute and hour keeps this to one wake per local date.
    condition = (
      can(regex("^cron\\(([0-9]|[1-5][0-9]) ([0-9]|1[0-9]|2[0-3]) [0-9A-Z,*?/#-]+ [0-9A-Z,*/-]+ [0-9A-Z,*?/#-]+ [0-9,*/-]+\\)$", var.startup_cron)) &&
      try((split(" ", var.startup_cron)[2] == "?") != (split(" ", var.startup_cron)[4] == "?"), false)
    )
    error_message = "startup_cron must be cron(min hour day month weekday year) with one fixed minute and hour, and ? in exactly one day field."
  }
}

variable "schedule_timezone" {
  type    = string
  default = "Europe/London"
  validation {
    condition     = can(regex("^(UTC|[A-Z][A-Za-z_]+(/[A-Z][A-Za-z_+-]+){1,2})$", var.schedule_timezone))
    error_message = "schedule_timezone must be an IANA time zone name."
  }
}

variable "idle_timeout_minutes" {
  type    = number
  default = 30
  validation {
    condition     = var.idle_timeout_minutes > 0 && floor(var.idle_timeout_minutes) == var.idle_timeout_minutes
    error_message = "idle_timeout_minutes must be a positive integer."
  }
}

variable "monthly_budget_usd" {
  type    = number
  default = 35
  validation {
    condition     = var.monthly_budget_usd > 0
    error_message = "monthly_budget_usd must be positive."
  }
}

variable "reserve_usd" {
  description = "Allowance for the secret, logs, automation, state and transfers."
  type        = number
  default     = 4.5
  validation {
    condition     = var.reserve_usd > 0 && var.reserve_usd < var.monthly_budget_usd
    error_message = "reserve_usd must be positive and less than monthly_budget_usd."
  }
}

variable "monthly_worker_hours" {
  description = "Upper cap. The effective allowance is the lower of this and what the budget affords."
  type        = number
  default     = 180
  validation {
    condition     = var.monthly_worker_hours > 0 && floor(var.monthly_worker_hours) == var.monthly_worker_hours
    error_message = "monthly_worker_hours must be a positive integer."
  }
}

variable "ipv4_hourly_usd" {
  type    = number
  default = 0.005
  validation {
    condition     = var.ipv4_hourly_usd > 0
    error_message = "ipv4_hourly_usd must be positive."
  }
}

variable "gp3_gib_month_usd" {
  type    = number
  default = 0.0928
  validation {
    condition     = var.gp3_gib_month_usd > 0
    error_message = "gp3_gib_month_usd must be positive."
  }
}

variable "budget_email" {
  description = "Recipient for budget and controller alerts. Stored in Terraform state."
  type        = string
  validation {
    condition     = can(regex("^[^@\\s,]+@[^@\\s,]+\\.[^@\\s,.]+$", var.budget_email))
    error_message = "budget_email must be an email address."
  }
}

variable "budget_scope" {
  description = "account covers all spend in the account. project needs an activated Project cost allocation tag."
  type        = string
  default     = "account"
  validation {
    condition     = contains(["account", "project"], var.budget_scope)
    error_message = "budget_scope must be account or project."
  }
}

variable "actual_alerts_usd" {
  type    = list(number)
  default = [25, 30, 35]
  validation {
    condition = try(
      length(var.actual_alerts_usd) == 3 &&
      var.actual_alerts_usd[0] > 0 &&
      var.actual_alerts_usd[0] < var.actual_alerts_usd[1] &&
      var.actual_alerts_usd[1] < var.actual_alerts_usd[2] &&
      var.actual_alerts_usd[2] == var.monthly_budget_usd,
      false
    )
    error_message = "actual_alerts_usd must be three increasing positive values ending at monthly_budget_usd."
  }
}

variable "ami_id" {
  description = "Pins a tested ECS GPU AMI. Null uses the current AWS recommendation."
  type        = string
  default     = null
  validation {
    condition     = var.ami_id == null || can(regex("^ami-[0-9a-f]{8,17}$", var.ami_id))
    error_message = "ami_id must be an AMI ID or null."
  }
}

variable "root_volume_gib" {
  type    = number
  default = 100
  validation {
    condition     = var.root_volume_gib >= 100 && floor(var.root_volume_gib) == var.root_volume_gib
    error_message = "root_volume_gib must be an integer of at least 100."
  }
}

variable "vllm_image" {
  type    = string
  default = "vllm/vllm-openai:v0.36.0"
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9./_-]*(:v?[0-9]+\\.[0-9]+\\.[0-9]+[A-Za-z0-9._-]*|(:[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64})$", var.vllm_image))
    error_message = "vllm_image must use a full release tag or a sha256 digest."
  }
}

variable "model_id" {
  description = "Public, ungated Hugging Face model."
  type        = string
  default     = "mistralai/Ministral-3-8B-Instruct-2512"
  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$", var.model_id))
    error_message = "model_id must be owner/name."
  }
}

variable "model_revision" {
  type    = string
  default = "d2ff65a33fc5f72d77a65a2bc366feefd44ca320"
  validation {
    condition     = can(regex("^[0-9a-f]{40}$", var.model_revision))
    error_message = "model_revision must be a full 40-character lowercase commit hash."
  }
}

variable "served_model_name" {
  type    = string
  default = "ministral-8b"
  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._-]*$", var.served_model_name))
    error_message = "served_model_name may contain letters, digits, dots, underscores and hyphens."
  }
}

variable "vllm_extra_args" {
  description = "Model-specific vLLM flags, one token per element. Replace when the model changes."
  type        = list(string)
  default = [
    "--tokenizer-mode", "mistral",
    "--config-format", "mistral",
    "--load-format", "mistral",
    "--language-model-only",
  ]
  validation {
    condition     = alltrue([for a in var.vllm_extra_args : length(trimspace(a)) > 0 && !can(regex("^--?[^=]*\\s", a))])
    error_message = "vllm_extra_args needs one token per element."
  }
}

variable "max_model_len" {
  type    = number
  default = 8192
  validation {
    condition     = var.max_model_len > 0 && floor(var.max_model_len) == var.max_model_len
    error_message = "max_model_len must be a positive integer."
  }
}

variable "max_num_seqs" {
  type    = number
  default = 4
  validation {
    condition     = var.max_num_seqs > 0 && floor(var.max_num_seqs) == var.max_num_seqs
    error_message = "max_num_seqs must be a positive integer."
  }
}

variable "gpu_memory_utilization" {
  type    = number
  default = 0.9
  validation {
    condition     = var.gpu_memory_utilization > 0 && var.gpu_memory_utilization < 1
    error_message = "gpu_memory_utilization must be between zero and one."
  }
}

variable "guard_model" {
  description = "Optional small safety model, served beside the main model on the same GPU and on port 8001."
  type = object({
    model_id               = string
    revision               = string
    gpu_memory_utilization = number
    max_model_len          = optional(number, 4096)
  })
  default = null
  validation {
    condition     = var.guard_model == null || can(regex("^[0-9a-f]{40}$", var.guard_model.revision))
    error_message = "guard_model.revision must be a full 40-character lowercase commit hash."
  }
  validation {
    condition = var.guard_model == null || try(
      var.guard_model.gpu_memory_utilization > 0 && var.guard_model.gpu_memory_utilization + var.gpu_memory_utilization <= 0.95, false
    )
    error_message = "gpu_memory_utilization and guard_model.gpu_memory_utilization share one GPU and may not exceed 0.95 together."
  }
}

variable "api_key_version" {
  description = "Increment to rotate the API key."
  type        = number
  default     = 1
  validation {
    condition     = var.api_key_version > 0 && floor(var.api_key_version) == var.api_key_version
    error_message = "api_key_version must be a positive integer."
  }
}

variable "https" {
  description = "Optional shared HTTPS endpoint for one client address."
  type = object({
    certificate_arn = string
    client_ipv4     = string
  })
  default = null
  validation {
    condition     = var.https == null || var.allow_expanded_costs
    error_message = "HTTPS adds a load balancer and needs allow_expanded_costs = true."
  }
  validation {
    condition = var.https == null || can(regex(
      "^arn:aws:acm:${var.region}:${var.aws_account_id}:certificate/[0-9a-f-]{36}$", var.https.certificate_arn
    ))
    error_message = "certificate_arn must be an ACM certificate in the selected account and region."
  }
  validation {
    condition = var.https == null || (
      can(regex("^[0-9]{1,3}(\\.[0-9]{1,3}){3}$", var.https.client_ipv4)) &&
      can(cidrhost("${var.https.client_ipv4}/32", 0)) &&
      try(var.https.client_ipv4 != "0.0.0.0", false)
    )
    error_message = "client_ipv4 must be a single IPv4 address without a prefix."
  }
}

variable "tags" {
  type    = map(string)
  default = {}
}
