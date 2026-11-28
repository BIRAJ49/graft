# Week 4 handoff — enterprise identity and GitHub inventory

**Status:** local recorded-provider acceptance passed. Live OIDC and GitHub App validation is open, as are Week 2 independent Maven, qualified runner and live staging gates. Do not treat the recorded provider as a pilot release.

## Delivered

- Ten specified API operations: startLogin, completeLogin, logout, listSessionTenants, selectTenant, listMembers, listInstallations, startInstallation, completeInstallation and ingestWebhook.
- Migrations `0004_identity` and `0005_github_reconcile` add durable browser session/flow storage, installation ownership routing, raw authenticated quarantine receipts and narrowly scoped ingress reconciliation permissions. Browser cookies identify a server-side session; switching tenants rotates CSRF and advances session generation without rotating the cookie. Session claims use current membership and repo grants; commands lock the current session generation.
- OIDC code flow with S256 PKCE, one-use browser-bound state, nonce, RS256/JWKS signature, issuer, audience, expiry, authorized party and recent auth_time checks. The configured endpoint client uses TLS hostname verification against a validated public IP, rejects private addresses and redirects, and uses no ambient proxy. The live adapter is not yet tested against an actual IdP; private issuers are not supported. Only configured tenant IDs are probed for membership.
- Recorded GitHub App setup, ownership verification, pending and connected callback paths, authenticated webhook deduplication, quarantine promotion, bounded reconciliation leases and retries. Revocation events immediately disable source access. Reconciliation never silently re-enables revoked repository bindings; explicit verified re-enrollment is required. No implicit grants are created for newly inventoried repositories.
- Live read-only adapter requests installation-scoped tokens and, for source, narrows to one repo. It verifies current installation/account ownership and repo identity. It compares pinned merge and parent trees, abstains on truncated/incomplete changed-file evidence, and retrieves bounded pinned source trees with verified blob identities. Symlinks, submodules and incomplete trees are rejected. No publication token is exposed.
- Console adds enterprise login, tenant picker, logout, integration list/connect, member and repo grant screens, and policy settings. Development identity buttons are visible only in Vite development mode.
- Week 2 local worker records the requester in newly queued jobs, rechecks current grants and enabled inventory before source access and publication, stores six recorded source archives, and verifies the generated build source commits match provider pins. Old queued drafts without a requester must be edited/resubmitted. The worker still only executes the known synthetic Maven catalog; it does not execute live customer repositories.

## Run locally

Bootstrap the development API and directory databases as in Week 1, using the new migrations. Existing fixture databases can run `python -m services.api.cli bootstrap` with the usual development variables; the seed command adds only missing new recorded identities and known fixture routes without resetting revoked existing grants. Provision a dedicated limited ingress login and grant only `graft_ingress,graft_quarantine`. Keep separate API (`graft_command`), worker (`graft_worker`) and approver (`graft_approver`) logins.

Set the Week 2/3 variables from their handoffs, plus:

```sh
export GRAFT_ENVIRONMENT=development
export GRAFT_IDENTITY_MODE=development
export GRAFT_GITHUB_MODE=recorded
export GRAFT_GITHUB_INGRESS_DATABASE_URL="<limited ingress login URL>"
export GRAFT_GITHUB_WEBHOOK_SECRET="recorded-fixture-webhook-not-production"
export GRAFT_EVIDENCE_DIRECTORY="$PWD/.graft-evidence/week4"
export GRAFT_PREVIEW_EVIDENCE_DIRECTORY="$GRAFT_EVIDENCE_DIRECTORY"
export GRAFT_REPLAY_RESULT="$GRAFT_EVIDENCE_DIRECTORY/result.json"
```

Use a new evidence directory and run Week 2 enrollment and gate first (current toolchain is JDK 21 and Maven 3.10.2). Supply pinned executable paths, separate DB URLs and local session secret. Then:

```sh
make week4-gate PYTHON=.venv/bin/python EVIDENCE="$GRAFT_EVIDENCE_DIRECTORY" MAVEN="$MAVEN" JAVA="$JAVA"
```

The gate uses the enrolled replay result, registers actual profiles and approved bundles, resolves a fresh provider-pinned preview, then runs API/console tests including Chromium. Browser ports are 5174 and 8013. For interactive development use the Week 3 commands and http://127.0.0.1:5173.

Recorded browser demo: choose **Sign in with enterprise identity**, then **shared-admin**, select **Graft Demo**, go to Integrations, click Connect GitHub App, select Request approval (pending) or Install 301 (verified). Use Repository access to grant a member access to the verified repository ID 301. Select Graft Other to see its own installation 201 and no primary-tenant installation; Install 401 is its recorded enrollment. Sign out to revoke the server-side session.

Recorded fixture identities are development-only. The synthetic seed remains Billing PR 7. The signed fictional event sample is `services/api/fixture-data/recorded-webhook.json`; its HMAC uses the public test secret above, not a real provider secret. Submit its raw body and headers exactly to the webhook endpoint. For reconciliation use `python -m services.api.reconcile --limit 100`; it promotes pending receipts for verified routes, expires unclaimed receipts older than seven days, and processes durable inventory reconciliation jobs. Run from an operator-controlled scheduler in a deployment; no daemon has been installed.

## Live staging configuration (not provisioned/tested)

Configure `GRAFT_IDENTITY_MODE=oidc` and `GRAFT_ENVIRONMENT=production`, a public HTTPS same-origin reverse proxy and a secure session secret. Use an approved IdP, explicitly configured values:

- GRAFT_PUBLIC_ORIGIN (HTTPS origin only)
- GRAFT_OIDC_ISSUER, GRAFT_OIDC_CLIENT_ID, GRAFT_OIDC_CLIENT_SECRET (if required), GRAFT_OIDC_AUTHORIZE_URL, GRAFT_OIDC_TOKEN_URL, GRAFT_OIDC_JWKS_URL
- GRAFT_IDENTITY_TENANTS (JSON array of provisioned UUIDs; map issuer+subject memberships in the cell)
- GRAFT_GITHUB_MODE=live, GRAFT_GITHUB_APP_ID, GRAFT_GITHUB_APP_SLUG, GRAFT_GITHUB_PRIVATE_KEY (PEM from secret manager), GRAFT_GITHUB_WEBHOOK_SECRET, GRAFT_GITHUB_ACCOUNT_TENANTS (JSON account-ID to tenant-UUID mapping verified by an operator), GRAFT_GITHUB_INGRESS_DATABASE_URL

Register the OIDC redirect URL /v1/auth/callback and GitHub setup URL /v1/integrations/github/callback on the configured origin; webhook /v1/integrations/github/events. Configure least-privilege GitHub App contents/metadata/pull_requests read permissions and installation/repository/PR/check events as required. Use external network egress restrictions, deployment-level rate limiting and redacted access logs (do not log callback codes/state). The live integration uses fixed GitHub API endpoints; the read-only broker is currently in-process, not a separately deployed credential-broker service. No production credentials were accessed or configured. Production object storage, webhook retention policy for promoted receipts, provider-side membership reconciliation, and isolated real-source execution must be qualified before production use.

## Week 5 source interface

`services/api/source_broker.py` exposes `read_seed(conn, principal, config, repo_id, pr)` and `read_snapshot(conn, principal, config, repo_id, revision)`. The caller must hold an authenticated tenant transaction; the service checks repository grants and availability, and the adapter checks live installation/account and repository identity. Snapshot returns repo_id, pinned commit SHA, archive bytes and archive_digest. Pass only the immutable tenant-scoped archive reference and digests to a qualified worker. Do not send app credentials to workers. For recorded fixture previews, inspect `provider_sources` in the preview manifest referenced by `demo.json`; the six archive files are named by SHA-256 without prefix. The current synthetic runner validates replay commits against these source pins, but reconstructs the known fixtures locally instead of running arbitrary provider archives.

## Verification (2026-11-27)

| Check | Observed result |
| --- | --- |
| Python API and worker tests | 24 passed; 5 new Week 4 tests and previous regressions |
| Generated API types, frontend build, Vitest | Passed; 6 unit tests |
| Playwright | 3 passed together (owner preview/retry, workload lifecycle, enterprise recorded sign-in/tenant/install/logout) |
| Contracts | 58 operations, 12 endpoint fixtures, 15 manifest fixture pairs verified |
| Provider-pinned Maven preview | Passed; Orders applicable, Search needs_review, Reporting already_fixed, Archive needs_review |
| Live OIDC/GitHub staging | Not run; no authorized provider credentials/configuration supplied |

Observed local provider preview campaign: `b6399215-e026-45ae-8c10-b3eb89edea0d`, preview `sha256:507f8705bc329e785b30db867ad6e2e6a332649555a402745817c25de0847afd`. Evidence saved in `.graft-evidence/week4/` (demo.json, result.json, lock.json, provider-gate.log, browser-tests.log, resolved-preview.png and digest-addressed archives). This demo used the then-current test capacity policy; the disposable test policy was restored to the enrolled fixture policy before regression testing. CI workflow now provisions a dedicated ingress fixture login and invokes the Week 4 gate; hosted CI was not executed here.

## Next

GitHub inventory reconciliation requires a complete set of unique repository IDs and a stable total across pages. Source reads validate returned commit, tree, and blob identities before accepting pinned evidence. The focused adapter tests use local provider responses.

Week 5 orchestration, verification attempts and publication must consume authorized pinned trees and scoped artifacts; require the independent/staging gate before any pilot deployment. No production campaign activation, real GitHub writes or live rollout were performed.
