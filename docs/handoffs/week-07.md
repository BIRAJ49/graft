# Week 7 rollout evidence

Apply cell migration `0011_reporting`. Configure `GRAFT_REPORTER_DATABASE_URL` with a login that can assume only `graft_reporter`. Configure `GRAFT_EVIDENCE_AUTHORITIES` with a JSON array of `tenant_id`, `issuer`, `audience` and pinned public `jwks` entries. Each projected workload token uses the audience `<audience>/<tenant_id>/reporter/<workload_id>/<generation>`. Graft verifies the token offline, then locks the registered workload and checks the issuer, subject, current generation and repository availability.

Submit complete active sets to `POST /v1/workloads/{id}/observations`. Use `unknown` with an empty set after a lost watch or incomplete relist. Retry the same canonical observation for a transient response failure. Use a new revision for any change in the serving set. Heartbeats renew the current complete set through `POST /v1/workloads/{id}/heartbeats`. Reporter handover invalidates the old audience and leaves coverage unknown until the successor reports.

Run the projector from a separate login granted `graft_projector` using `python -m services.worker.evidence --tenant <tenant-id>`. New observations and their projection jobs commit together. The projector uses Graft's trust-aware PostgreSQL projection. CloudWard continues to read the current serving state through its existing connector.

Run `uv run --frozen pytest services/api/tests/test_reporting.py` for reporter token tests. A migrated and seeded test cell with dedicated API and reporter logins also exercises canonical replay, conflict, heartbeat, and reporter rotation.

The Kubernetes reporter uses a read-only, namespace-scoped kube context that can get the Service and list Pods and EndpointSlices. Mount a Graft-audience projected token with a 600-second lifetime separately from the Kubernetes API credentials. Use an owner-controlled persistent volume for the outbox and one scheduled process per workload and reporter generation.

```sh
python -m services.reporter.kubernetes \
  --context graft-reporter --namespace orders --service orders --container app \
  --workload '<Graft workload UUID>' --generation 1 \
  --state /var/lib/graft-reporter/observations.sqlite3 \
  --graft-origin https://graft.internal.example --token-file /run/reporter/graft-token
```

The reporter submits a complete set when serving Pods resolve to named OCI digests and the EndpointSlice inventory remains stable during collection. Incomplete inventory produces an unknown receipt. A retry reuses the saved revision after a lost response. Use a reporter handover when replacing a lost outbox volume.

## Build attestations and assessment

Apply `0012_build_attestation` and configure `GRAFT_ATTESTER_DATABASE_URL` with a dedicated login granted `graft_attester`. Each `GRAFT_BUILDER_TRUST` entry contains a tenant ID, repository ID, builder trust policy and Ed25519 public keys in hex. Register the canonical trust policy digest in `POST /v1/builders` as a repository administrator. The builder token uses audience `<audience>/<tenant_id>/builder/<builder_id>`. Each signed statement includes the exact workflow path, repository, ref, module, profile, source commit and OCI/Maven digests.

Attestation submission verifies the DSSE signature and immutable bindings, then queues package assessment. Revoking the builder immediately removes its live and historical contribution. Assessment reads and temporary downloads use current repository and workload authorization. Owners can record and revoke an expiring workload exclusion.

The projector accepts `--recorded-root <enrolled-evidence-directory>` in recorded development mode. This evaluator compares the actual OCI package and runtime jar to enrolled Maven outputs and verifies a fixed package against the exact merge source and sealed criteria. Other builds need a qualified evaluator. Live qualification still needs an authorized builder, registry, isolated evaluator and Kubernetes reporter deployment.
