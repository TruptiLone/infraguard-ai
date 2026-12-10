variable "region" {
  description = "AWS region"
  type        = string
  default     = "us-west-2"
}

variable "environment" {
  description = "Name used in resource names and tags"
  type        = string
  default     = "dev"
}

variable "vpc_cidr" {
  description = "VPC address range; split into two public and two private subnets"
  type        = string
  default     = "10.40.0.0/16"
}

variable "kubernetes_version" {
  description = "EKS control plane version"
  type        = string
  default     = "1.31"
}

variable "node_instance_type" {
  description = "Worker node type. TimescaleDB, Kafka clients and Spark need about 8 GiB together."
  type        = string
  default     = "t3.large"
}

variable "node_count" {
  description = "Desired worker nodes (min 1, max node_count + 1)"
  type        = number
  default     = 2

  validation {
    condition     = var.node_count >= 1 && var.node_count <= 5
    error_message = "node_count must be between 1 and 5."
  }
}

variable "msk_instance_type" {
  description = "MSK broker type"
  type        = string
  default     = "kafka.t3.small"
}

variable "kafka_version" {
  description = "MSK Kafka version; matches the 3.9 broker used locally"
  type        = string
  default     = "3.9.x"
}

variable "kafka_users" {
  description = "SCRAM users created in Secrets Manager (same least-privilege users as ADR-019)"
  type        = set(string)
  default     = ["admin", "producer", "ingest", "spark"]
}

variable "monthly_budget_usd" {
  description = "Monthly cost cap; alerts at 50%, 80% and 100% of forecast/actual spend"
  type        = number
  default     = 50

  validation {
    condition     = var.monthly_budget_usd > 0
    error_message = "A positive budget is required before anything is created."
  }
}

variable "budget_alert_email" {
  description = "Address that receives budget alerts"
  type        = string
}

variable "admin_cidrs" {
  description = "Networks allowed to reach the EKS API endpoint"
  type        = list(string)

  validation {
    condition     = alltrue([for c in var.admin_cidrs : c != "0.0.0.0/0"])
    error_message = "Do not open the Kubernetes API to the whole internet."
  }
}
