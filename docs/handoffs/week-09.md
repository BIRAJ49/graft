# Week 9 cell operations

## Directory and isolation

Migrate the tenant cell and the independent directory database. The directory is authoritative for each tenant's cell ID, increasing writer epoch, and deletion tombstone. Enroll a route before serving a tenant. Configure `GRAFT_CELL_ID` and `GRAFT_DIRECTORY_GUARD_DATABASE_URL` with a dedicated login that can assume only `graft_directory_guard`. Set them consistently on the HTTP API, verification workers, evidence projector, signer and publication broker.

The guard holds a directory share lock through authorized cell operations. Signed GitHub deliveries for enrolled installations and release-catalog writes use the same fence. Promotion and offboarding obtain an exclusive lock before changing ownership. A recorded publisher also supplies its configured epoch. Restore the cell away from traffic and consult the live directory before admitting requests. Keep independent directory backups outside cell restore procedures.

Run `psql -X -v ON_ERROR_STOP=1 "$GRAFT_DIRECTORY_MIGRATION_URL" -f docs/contracts/directory-ops-cases.sql` in a disposable directory to check promotion, stale writers, tombstones and idempotent retry.

## Offboarding and retention

The recent-authenticated tenant admin submits `POST /v1/tenant/offboarding` using the normal CSRF and idempotency headers. The response records a durable request. Run `python -m services.worker.offboarding --tenant <tenant-id> --backup-days <retention>` with the separated offboarder and directory-operator logins to fence access and record the backup expiry. The command commits the tombstone before marking the request fenced. An interrupted run can safely retry the same request.

An authorized storage operator must complete and validate purge across the cell, artifact/object store, logs, indexes, and backup lifecycle. Tenant-aware object purging and recovery validation require the selected production storage provider. The development evidence directory is shared and has no tenant deletion adapter.

Use `python -m services.worker.maintenance --tenant <tenant-id> metrics` under `graft_monitor` for queue age, expired leases, unsigned snapshots and unknown workload counts. Use the separate `graft_retention` identity for batched raw observation retention. Retention preserves the latest active receipt and every receipt still needed by a sealed campaign's historical projection.

## Deployment

The [cell module](../../infra/cell/README.md) packages the API, console and scheduled projector for an existing Kubernetes cluster. Staging qualification requires the managed database and storage endpoints, private ingress and egress, a qualified runner and package broker, and the approved publisher and reporter configuration.
