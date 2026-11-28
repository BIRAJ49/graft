variable "namespace" {
  type        = string
  description = "Namespace for one Graft cell."
}

variable "api_image" {
  type        = string
  description = "API and projector image pinned by digest."
  validation {
    condition     = can(regex("^.+@sha256:[0-9a-f]{64}$", var.api_image))
    error_message = "Use an immutable API image digest."
  }
}

variable "console_image" {
  type        = string
  description = "Console image pinned by digest."
  validation {
    condition     = can(regex("^.+@sha256:[0-9a-f]{64}$", var.console_image))
    error_message = "Use an immutable console image digest."
  }
}

variable "api_runtime_secret" {
  type        = string
  description = "Name of an externally managed Kubernetes Secret for the API identity and runtime configuration."
}

variable "projector_runtime_secret" {
  type        = string
  description = "Name of a separate externally managed projector Secret."
}

variable "projector_tenants" {
  type        = map(string)
  description = "Map of short, DNS-safe scheduler names to enrolled tenant UUIDs."
  default     = {}
  validation {
    condition = alltrue([
      for name, tenant in var.projector_tenants :
      can(regex("^[a-z0-9]([a-z0-9-]{0,24}[a-z0-9])?$", name)) &&
      can(regex("^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$", tenant))
    ])
    error_message = "Use scheduler names of at most 26 characters and canonical tenant UUIDs."
  }
}

variable "export_claim" {
  type        = string
  description = "Existing claim for the shared signed export store, mounted read-only by the API."
}

variable "replicas" {
  type        = number
  description = "Number of replicas for each stateless HTTP component."
  default     = 2
  validation {
    condition     = var.replicas >= 1 && var.replicas <= 10 && floor(var.replicas) == var.replicas
    error_message = "Use an integer replica count between one and ten."
  }
}
