# Week 1 handoff

## Scope

The Python 3.12 FastAPI service implements `readSession`, `readSettings`, `updateSettings`, `listRepositories`, `listGrants`, `updateGrant`, `listCampaigns`, `createCampaign`, `readCampaign`, `updateDraft`, and `listTargets`. The campaign actions route rejects activation of an unresolved draft. The API and the database test suite use the source schemas and published OpenAPI from this repository.

| Fixture | Identity or input |
| --- | --- |
| Graft Demo tenant | `10000000-0000-4000-8000-000000000001` |
| Graft Other tenant | `10000000-0000-4000-8000-000000000002` |
| Billing seed | Repository `101`, example pull request `7`, selected path `billing/pom.xml` |
| Targets | Orders `102`, Search `103`, Reporting `104`, Archive `105` |
| Mapped workload | Orders production `10000000-0000-4000-8000-000000000201` |
| Expected workload without a binding | Orders secondary in production |
| Restricted identities | `maintainer` and `viewer` can read Orders. `other-owner` is in the other tenant. |

## Reproduce the slice

Use the [Compose quickstart](../../README.md#run-the-campaign-api-locally) to create a persisted draft for Week 2. The demo resolves the current policy and build-profile digests from their API records. The draft's seed SHAs and resolved preview fields begin empty. The preview job stores its campaign ID, revision and input digest.

For native development, use Python 3.12 and PostgreSQL 18. Create two empty databases and a limited login role for the API. Set `GRAFT_MIGRATION_DATABASE_URL` and `GRAFT_DIRECTORY_MIGRATION_URL` to the database-owner URLs. Set `GRAFT_DEV_RUNTIME_ROLE` if the runtime login has a name other than `graft_app`.

```sh
uv sync --locked
GRAFT_ENVIRONMENT=development .venv/bin/python -m services.api.cli bootstrap
```

Set `GRAFT_DATABASE_URL` to the limited runtime URL and `GRAFT_SESSION_SECRET` to a local signing secret of at least 32 characters. Start the API and run the demo from another shell.

```sh
GRAFT_ENVIRONMENT=development GRAFT_IDENTITY_MODE=development \
  .venv/bin/uvicorn services.api.app:app --host 127.0.0.1 --port 8000
.venv/bin/python -m services.api.demo
```

The initial Alembic revisions checksum the reference SQL files. Use a new migration for later schema changes and preserve the bytes used by the initial revisions. The cell and directory migrations use separate databases.

Campaign cursors use descending creation time and UUID. Repository and target cursors use ascending repository ID. Grant cursors use a stable digest of issuer and subject. Cursors are signed and tenant-, identity-, authorization-, and filter-scoped. During Week 1, browser writes serialize on the tenant row to keep authorization, idempotency receipts and draft changes atomic.

## Verification

| Command or scenario | Observed result |
| --- | --- |
| `make verify-spec` with fresh disposable cell and directory databases | Passed on PostgreSQL 18.3. |
| `make test-api PYTHON=.venv/bin/python` with `GRAFT_TEST_DATABASE_URL` set to the seeded runtime login | Six passed. Covers persistence after restart, concurrent retries, preview reset, validation, CSRF, repository and tenant visibility, policy and grant changes, and the development identity guard. |
| Native Uvicorn and `python -m services.api.demo` over loopback | Draft creation and reads succeeded. The mapped Orders workload was unknown and the second expected workload was visible as a gap. |
| `docker compose config --quiet` | Configuration passed validation. The Docker daemon was unavailable for a container run. |

The native smoke run created draft `ef0d19a7-1a7a-4e05-b6ad-fd85d2a40e74` in the disposable test database. It used policy digest `sha256:de4fb0175f2b937afb479cd03f383fe592f702ddff8f918349c2756b310d5a6a` and Orders profile `sha256:7f1c022eec2fa863fec3cf3c6c689720a44b2a60c87d0ab45ca6634ba524cffd`. The demo reads these values again when it creates a new local draft.

## Open gates

| Gate | Owner | Required evidence |
| --- | --- | --- |
| Real Maven replay | Build engineer | Approved historical source, an isolated runner, and base, version-only and transferred-edit results. |
| Staging artifact and serving replay | Evidence engineer | Approved builder identity, registry and disposable namespace. Verified image packaging, canary and rollback. |
| Preview and later campaign actions | Orchestration engineer | Consume the revision-pinned preview job and seal a resolved preview before activation. |
