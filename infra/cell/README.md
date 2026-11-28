# Graft Kubernetes cell

This module deploys the Graft API, console, and an evidence-projection schedule per configured tenant. It takes immutable OCI image digests and uses separate pre-created API and projector Secrets. Provision a private cluster, two independent managed PostgreSQL databases, an export storage claim, TLS ingress, secret delivery, and network policy before applying the module.

Build the images from the repository root with `docker build -f services/api/Dockerfile .` and `docker build -f apps/console/Dockerfile .`. Publish the reviewed images to the authorized registry and supply their resolved digests. Build and qualification of the customer-code VM are separate from packaging this API image.

Set `GRAFT_EVIDENCE_EXPORT_DIRECTORY=/var/lib/graft/exports` in the API runtime configuration. Give its claim read-only API access and grant write access to the separate signer identity. The API and projector use different database logins. Install the `cell` and `directory` Alembic heads using the migration identities before rolling out the API.

Route console traffic to `graft-console`, and API paths under `/v1` plus `/internal/v1/cloudward` to `graft-api` on the corresponding authorized networks. Configure trusted proxy addresses, forward the original HTTPS host and scheme, and keep the CloudWard path private. Do not expose the development login routes in staging. Restrict egress to the selected PostgreSQL, identity and provider endpoints.

Validate without applying.

```sh
terraform -chdir=infra/cell init -backend=false
terraform -chdir=infra/cell validate
terraform -chdir=infra/cell fmt -check
```

Use the [operations handoff](../../docs/handoffs/week-09.md) for migration, failover, retention, and offboarding.
