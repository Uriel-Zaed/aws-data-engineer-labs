variable "region" {
  description = "Region for the state bucket."
  type        = string
  default     = "us-east-1"
}

variable "alert_email" {
  description = "Address that receives the budget alerts. Set it in terraform.tfvars, which git ignores."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alert_email))
    error_message = "alert_email must be an email address."
  }
}

variable "budget_usd" {
  description = "Spending limit for all projects together."
  type        = number
  default     = 20
}

variable "alert_at_usd" {
  description = "Send an email when spending passes each of these amounts."
  type        = set(number)
  default     = [5, 10, 15]
}
