terraform {
  required_version = ">= 1.6.0"

  required_providers {
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 3.0"
    }
  }
}

locals {
  namespace = var.namespace
  apps = {
    api = {
      image       = var.api_image
      port        = 8000
      environment = var.api_runtime_secret
    }
    console = {
      image       = var.console_image
      port        = 8080
      environment = null
    }
  }
}

resource "kubernetes_namespace_v1" "cell" {
  metadata {
    name = local.namespace
    labels = {
      "pod-security.kubernetes.io/enforce" = "restricted"
      "pod-security.kubernetes.io/audit"   = "restricted"
    }
  }
}

resource "kubernetes_deployment_v1" "app" {
  for_each = local.apps

  metadata {
    namespace = kubernetes_namespace_v1.cell.metadata[0].name
    name      = "graft-${each.key}"
  }

  spec {
    replicas = var.replicas
    selector {
      match_labels = { app = "graft-${each.key}" }
    }
    template {
      metadata {
        labels = { app = "graft-${each.key}" }
      }
      spec {
        automount_service_account_token = false
        security_context {
          run_as_non_root = true
          seccomp_profile {
            type = "RuntimeDefault"
          }
        }

        container {
          name              = each.key
          image             = each.value.image
          image_pull_policy = "IfNotPresent"
          port {
            container_port = each.value.port
            name           = "http"
          }
          dynamic "env_from" {
            for_each = each.value.environment == null ? [] : [each.value.environment]
            content {
              secret_ref {
                name = env_from.value
              }
            }
          }
          dynamic "volume_mount" {
            for_each = each.key == "api" ? [var.export_claim] : []
            content {
              name       = "signed-exports"
              mount_path = "/var/lib/graft/exports"
              read_only  = true
            }
          }
          readiness_probe {
            http_get {
              path = "/healthz"
              port = "http"
            }
            period_seconds  = 5
            timeout_seconds = 3
          }
          security_context {
            allow_privilege_escalation = false
            capabilities {
              drop = ["ALL"]
            }
          }
          resources {
            requests = { cpu = "100m", memory = "128Mi" }
            limits   = { cpu = "1", memory = "512Mi" }
          }
        }
        dynamic "volume" {
          for_each = each.key == "api" ? [var.export_claim] : []
          content {
            name = "signed-exports"
            persistent_volume_claim {
              claim_name = volume.value
              read_only  = true
            }
          }
        }
      }
    }
  }
}

resource "kubernetes_service_v1" "app" {
  for_each = local.apps

  metadata {
    namespace = kubernetes_namespace_v1.cell.metadata[0].name
    name      = "graft-${each.key}"
  }
  spec {
    type     = "ClusterIP"
    selector = { app = "graft-${each.key}" }
    port {
      port        = 80
      target_port = "http"
    }
  }
}

resource "kubernetes_cron_job_v1" "projector" {
  for_each = var.projector_tenants

  metadata {
    namespace = kubernetes_namespace_v1.cell.metadata[0].name
    name      = "graft-projector-${each.key}"
  }
  spec {
    schedule                      = "* * * * *"
    timezone                      = "Etc/UTC"
    concurrency_policy            = "Forbid"
    successful_jobs_history_limit = 1
    failed_jobs_history_limit     = 2
    job_template {
      metadata {}
      spec {
        backoff_limit           = 1
        active_deadline_seconds = 50
        template {
          metadata {
            labels = { app = "graft-projector" }
          }
          spec {
            automount_service_account_token = false
            restart_policy                  = "Never"
            security_context {
              run_as_non_root = true
              seccomp_profile {
                type = "RuntimeDefault"
              }
            }
            container {
              name    = "projector"
              image   = var.api_image
              command = ["python", "-m", "services.worker.evidence", "--tenant", each.value]
              env_from {
                secret_ref {
                  name = var.projector_runtime_secret
                }
              }
              security_context {
                allow_privilege_escalation = false
                capabilities {
                  drop = ["ALL"]
                }
              }
              resources {
                requests = { cpu = "100m", memory = "128Mi" }
                limits   = { cpu = "1", memory = "512Mi" }
              }
            }
          }
        }
      }
    }
  }
}
