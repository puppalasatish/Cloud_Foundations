# EXAMPLE ONLY - a learning skeleton, not a production landing zone.
# Authentication comes from your environment (az login / OIDC in CI). No credentials live here.
terraform {
  required_version = ">= 1.6.0"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }

  # Remote state is strongly recommended for anything shared, e.g.:
  # backend "azurerm" {
  #   resource_group_name  = "tfstate-rg"
  #   storage_account_name = "<your-state-account>"
  #   container_name       = "tfstate"
  #   key                  = "bookshelf/aks.tfstate"
  # }
}

provider "azurerm" {
  features {}
  subscription_id = var.subscription_id
}