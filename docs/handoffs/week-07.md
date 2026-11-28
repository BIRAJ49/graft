# Week 7 rollout evidence

Apply cell migration `0011_reporting`. Configure `GRAFT_REPORTER_DATABASE_URL` with a login that can assume only `graft_reporter`. Configure `GRAFT_EVIDENCE_AUTHORITIES` with a JSON array of `tenant_id`, `issuer`, `audience` and pinned public `jwks` entries. Each projected workload token uses the audience `<audience>/<tenant_id>/reporter/<workload_id>/<generation>`. Graft verifies the token offline, then locks the registered workload and checks the issuer, subject, current generation and repository availability.

Submit complete active sets to `POST /v1/workloads/{id}/observations`. Use `unknown` with an empty set after a lost watch or incomplete relist. Retry the same canonical observation for a transient response failure. Use a new revision for any change in the serving set. Heartbeats renew the current complete set through `POST /v1/workloads/{id}/heartbeats`. Reporter handover invalidates the old audience and leaves coverage unknown until the successor reports.

Run the projector from a separate login granted `graft_projector` using `python -m services.worker.evidence --tenant <tenant-id>`. New observations and their projection jobs commit together. The projector uses Graft's trust-aware PostgreSQL projection. CloudWard continues to read the current serving state through its existing connector.

Run `uv run --frozen pytest services/api/tests/test_reporting.py` for reporter token tests. A migrated and seeded test cell with dedicated API and reporter logins also exercises canonical replay, conflict, heartbeat, and reporter rotation.
