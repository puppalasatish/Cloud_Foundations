variable "subscription_id" {
  description = "Azure subscription to deploy into (pass via TF_VAR_subscription_id, never commit it)."
  type        = string
}

variable "name" {
  description = "Short name used as a prefix for every resource."
  type        = string
  default     = "bookshelf"

  validation {
    condition     = can(regex("^[a-z][a-z0-9]{2,11}$", var.name))
    error_message = "name must be 3-12 lowercase letters/digits and start with a letter."
  }
}

variable "environment" {
  description = "Environment label, e.g. dev or prod."
  type        = string
  default     = "dev"
}

variable "location" {
  description = "Azure region. Pick one that has availability zones."
  type        = string
  default     = "centralindia"
}

variable "kubernetes_version" {
  description = "AKS version. Leave null to use the region default."
  type        = string
  default     = null
}

variable "system_node_vm_size" {
  type    = string
  default = "Standard_D2s_v5"
}

variable "app_node_vm_size" {
  type    = string
  default = "Standard_D4s_v5"
}

variable "app_node_min_count" {
  type    = number
  default = 1
}

variable "app_node_max_count" {
  type    = number
  default = 5
}

variable "admin_group_object_ids" {
  description = "Entra ID group(s) that get cluster-admin through Azure RBAC."
  type        = list(string)
  default     = []
}

variable "tags" {
  type    = map(string)
  default = {}
}