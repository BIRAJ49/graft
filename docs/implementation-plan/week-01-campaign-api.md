# Week 1 prompt — Spec verification and campaign API

## Prompt

Implement Week 1 of Graft in the repository root. The first milestone is a running API that persists a draft campaign and returns its target repositories. Use Python 3.12, FastAPI, Pydantic, SQLAlchemy, Psycopg, Alembic, and PostgreSQL 18. Start from the [public API contract](../contracts/openapi.yaml), [core schema](../schema.sql), [production schema](../production.sql), and [runtime protocols](../protocols.md).

Run `make verify-spec` first with separate disposable cell and directory databases. Assign a build engineer and an evidence engineer to the Week 2 staging replay. Confirm the approved sample repository, runner, registry, GitHub build identity and disposable Kubernetes namespace before adding UI work. The [roadmap](roadmap.md) defines API ownership and independent release gates.

**API operations** — `readSession`, `readSettings`, `updateSettings`, `listRepositories`, `listGrants`, `updateGrant`, `listCampaigns`, `createCampaign`, `readCampaign`, `updateDraft`, `listTargets`

**Target directories** — `services/api`, `domain`, `docs/contracts`.

### Build

1. Set up the API package, pinned dependencies, a PostgreSQL Docker Compose service, and a documented local start command. Apply the reference schema and runtime grants in order and provision the separate directory database. Seed the signed fixture baseline and evaluator approvals and register the fixture package policy before its build profile. Run each migration once on clean databases. Use the limited runtime roles for API connections.
2. Seed one fictional GitHub organization, one owner, one viewer with narrower access, a second tenant, and a few repositories. Implement a development-only sign-in path that can issue a local session cookie and CSRF token. Ensure production startup rejects the development identity mode.
3. Implement `GET /v1/session`, `GET /v1/settings`, campaign create/read/list, revision-checked draft editing, target listing and repository inventory. Source `policy_digest` from persisted tenant settings and reject an obsolete digest. Register fixture reactor profiles and module IDs. Persist the draft, predecessor and nullable seed SHAs. Editing clears the prior preview. Apply the cell schemas and runtime grants before adding routes. Implement revision-checked settings patches and repository grants against fixture identities. Return scoped campaign summaries to maintainers who lack seed access.
4. Require CSRF for browser writes. Store the actor-scoped idempotency key, normalized request digest, and response atomically. Bind database tenant context to each transaction. Use stable ordering, documented pagination, and contract-shaped errors. Add route tests backed by real PostgreSQL.

### Acceptance

- A local command starts the API and database from a clean checkout. Create a draft with GitHub unavailable, read its pending preview and targets after restart, and show that activation without a resolved seed and matching preview fails.
- Replaying the same create request returns the same draft. A changed body using the same key returns 409. Invalid fields, absent CSRF, and cross-tenant or unauthorized reads return the contractually expected errors.
- CI runs the migrations, API tests, and existing SQL coverage cases against PostgreSQL. Runtime access is tested with a non-owner database role.

### Handoff

Keep the stable local quickstart in the README. Record fixture IDs, implemented operations, test outputs and remaining gaps in a Week 1 handoff under `docs/handoffs/`. Give [Week 2](week-02-maven-baseline.md) a persisted draft and its policy and profile digests.
