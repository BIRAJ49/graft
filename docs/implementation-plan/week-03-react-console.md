# Week 3 prompt — React console connected to the API

## Prompt

Start local console integration after Week 2 produces a resolved synthetic preview. Use the same fixture for the initial console. Build a thin React, TypeScript, and Vite console with Tailwind CSS, React Router, and TanStack Query. A user can sign in locally, create a draft and inspect resolved preview evidence. The independent Maven and live serving proof remain pilot release requirements. Read the [public API contract](../contracts/openapi.yaml) and [architecture](../architecture.md).

**API operations** — `readSeedCandidate`, `getPreviewArtifact`, `listWorkloads`, `registerWorkload`, `updateWorkload`, `retireWorkload`

**Target directories** — `apps/console`, `services/api`.

### Build

1. Generate TypeScript API types from OpenAPI and add a validation command that detects drift. Route requests through a same-origin development proxy. Keep session cookies and CSRF handling in the typed API client. Generate an idempotency key per submission and preserve it across a network retry.
2. Add a campaigns list, a draft creation form, and a campaign detail route. Use the repository inventory API for seed and target selection. Capture the approved seed reference, changed paths, library coordinates, target version, build profiles, and the repository scope required by the contract.
3. Load changed paths and hunk digests through `readSeedCandidate` with a recorded provider. Use default branches and registered default profiles in the wizard. Reopening a draft restores its selected paths, required checks and workload IDs. Show preview decisions, unresolved types and mapping gaps. Use the typed decision evidence and preview artifact API before attempts exist. Connect verified attempt artifacts when Week 5 delivers them. Add accessible loading, validation and retry states.
4. Add Vitest checks for submission and query behavior. Add a Playwright test that uses the running API and creates a draft from the browser, opens its detail route, and reloads it. Expose one documented development command set that launches both services.

5. Add workload list, registration, freshness updates and retirement behind the existing admin boundary. Show expected service/environment entries that lack reporter bindings. Test that retirement keeps the sealed denominator and prevents new observations.

### Acceptance

- A new draft appears in the campaign list immediately and survives a refresh. The detail screen shows the targets already persisted by the API.
- Double submission and a retried request yield one draft. An authorized user sees a clear error for invalid data. A restricted user only sees permitted records and totals.
- The browser test exercises the real API and database and displays a replay-produced preview and abstention. Frontend checks, generated types, and Week 1–2 tests pass.

### Handoff

Record the browser command, URLs, named demo states, and test results. Identify the settings and integration screens to connect in [Week 4](week-04-identity-github.md).
