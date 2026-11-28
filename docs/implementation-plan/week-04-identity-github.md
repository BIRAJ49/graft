# Week 4 prompt — Enterprise identity and GitHub inventory

## Prompt

Implement organization onboarding and provider access for Graft. Use the Week 3 console and Week 1 session boundary. Follow the OIDC and repository grant matrix in [runtime protocols](../protocols.md), the [GitHub workflow](../workflow.md), and the [OpenAPI contract](../contracts/openapi.yaml). Use a local recorded adapter and an authorized staging GitHub App if available.

**API operations** — `startLogin`, `completeLogin`, `logout`, `listSessionTenants`, `selectTenant`, `listMembers`, `listInstallations`, `startInstallation`, `completeInstallation`, `ingestWebhook`

**Target directories** — `services/api`, `adapters`, `apps/console`.

### Build

Work in two slices. Complete the identity session, tenant selection and repository authorization checks first. Then add GitHub enrollment, callback success and pending-approval paths, signed webhooks and provider reads.

1. Add enterprise OIDC sign-in with PKCE, single-use state, nonce, issuer and audience validation, and expiry. Map issuer and subject to tenant membership. Enforce role and repository grants in the API, including query counts, cursor filters and all object lookups. Connect the Week 1 settings and grant commands to enterprise identities. Enforce recent authentication for tenant administration.
2. Implement GitHub App enrollment and a callback that returns 303 to the allowlisted settings page. Bind the callback to the admin session and tenant. Verify installation and repository inventory, reconcile provider changes, and keep scoped credentials in the broker.
3. Verify raw-body HMAC before persisting receipts. Quarantine authenticated receipts for unclaimed installations under the restricted pre-tenant role. Promote receipts only after ownership is verified. Reconcile known installation events by delivery identity.
4. Add a read-only adapter that fetches merged PR metadata and source trees at pinned SHAs. Connect the installation and grant screens. Reuse the workload lifecycle from Week 3.

Complete OIDC login, callback, logout, tenant choices and authorized selection, member and installation listings, and GitHub connect, callback and events. Connect recorded seed reads and Week 2's replay to authorized pinned GitHub snapshots.

### Acceptance

- Two test tenants can sign in and select their own installations. A reused or tenant-mismatched install callback fails, a duplicate webhook queues work once, and a revoked grant removes access.
- Repository transfer or uninstall disables new source access. An Orders-only maintainer sees filtered campaign totals and cannot read Billing seed fields or artifacts.
- Validate against a dedicated staging installation if provisioned. Record checks actually run and the provider configuration needed for any deferred live test.

### Handoff

Document the source adapter interface, configuration variable names, staging setup, and a redacted signed event fixture. Give [Week 5](week-05-workflow-verification.md) a repeatable way to obtain pinned seed and target trees.
