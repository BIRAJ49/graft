# Week 3 handoff — React console

**Status:** Local Week 3 implementation and acceptance passed. Week 2 independent Maven and live staging gates remain open; this is not a production/pilot release or a waiver of those prerequisites.

## Delivered

- `apps/console`: React 19, TypeScript, Vite, Tailwind CSS, React Router, TanStack Query; npm lockfile and checked-in OpenAPI-generated types.
- Same-origin proxy, HTTP-only cookie session, CSRF in the typed API client, one idempotency key per logical submission, retry using the original request body/key, synchronous double-submit guard and cache clearing on identity switch. Repository, campaign, target and workload pagination follows the API's cursor.
- Campaign list, creation and edit wizard, detail route, recorded seed file/hunk inspection, profile and default branch selection, selected workload mapping, explicit unmapped service/environment entries, required CI check definitions, preview decision and abstention evidence, criteria and authorized artifact links. Existing required checks and workload mappings are restored on editing. Hunk digests are visible; the bounded Week 2 worker supports whole-file selections, not narrowed hunk replay. Attempt artifacts and activation are later scope.
- Workload list, registration, freshness update and terminal retirement using admin/repository authorization and expected configuration revision. Retired workload remains in historical campaign scope. New observations after retirement are rejected by the existing database trigger.
- Six API operations: `readSeedCandidate`, `getPreviewArtifact`, `listWorkloads`, `registerWorkload`, `updateWorkload`, `retireWorkload`. The recorded provider is restricted to the synthetic tenant's Billing PR 7 and stores its actual generated source SHAs and hunk digests. Artifact links are signed, short-lived, session/actor/tenant/preview-bound and reauthorize on download; JSON bytes are verified against the content digest. The local evidence store is development-only and is not a production object broker.
- The `0003_preview_status` cell migration exposes queued, running, failed and ready states. Preview publication checks both bundle approvals in the transaction. Run the migration before restarting an existing local API.

## Local development

Use the migrated/seeded disposable PostgreSQL cell from Week 1 and enrolled/pinned Week 2 fixture inputs. Run Week 2's local gate once to register the actual profile and approved deterministic baseline. Use a separate worker login. Do not use customer repositories or a production database.

Set the following in the development shell (URLs and secret are local operator-provided values):

```sh
export GRAFT_ENVIRONMENT=development
export GRAFT_IDENTITY_MODE=development
export GRAFT_DATABASE_URL="<limited API login URL>"
export GRAFT_SESSION_SECRET="<local secret at least 32 characters>"
export GRAFT_PREVIEW_EVIDENCE_DIRECTORY="$PWD/.graft-evidence/week2-current"
```

Install dependencies and launch the services from the repository root in two terminals:

```sh
npm ci --prefix apps/console
.venv/bin/python -m uvicorn services.api.app:app --host 127.0.0.1 --port 8000
```

```sh
make console-dev
```

Open http://127.0.0.1:5173. The Vite proxy forwards /v1, /dev and /healthz to http://127.0.0.1:8000. For alternate ports use GRAFT_CONSOLE_PORT and GRAFT_API_ORIGIN.

Demo states:
- Sign in as `owner`, create a campaign with Billing PR 7, select both reviewed files, example:client / 4.2.1, Orders, Search, Reporting and Archive with the enrolled default profile. Map orders-primary / production and add orders-secondary / production as an unmapped entry. Source preview is pending until the worker processes the job.
- From a separate worker shell, use the pinned Maven/JDK executable paths, GRAFT_WORKER_DATABASE_URL, and the command below. The UI polls queued preview and targets.
- Sign in as `viewer` to see Orders-only data; Billing source artifacts are denied. Sign in as `admin` to register/freshness-update/retire workloads. The `maintainer` and `other-owner` identities remain available.

```sh
.venv/bin/python -m services.worker.preview --campaign <draft-uuid> \
  --output "$GRAFT_PREVIEW_EVIDENCE_DIRECTORY" --maven "$MAVEN" --java "$JAVA"
```

## Verification

Set GRAFT_TEST_DATABASE_URL to the disposable API role URL; also set GRAFT_REPLAY_RESULT and GRAFT_EVIDENCE_DIRECTORY to the absolute paths of Week 2's result.json and evidence directory. Supply GRAFT_WORKER_DATABASE_URL and the pinned MAVEN and JAVA paths. Retain the API environment above. The test harness uses dedicated ports 5174 (console) and 8013 (API) and starts/stops both processes itself. First install the browser with `cd apps/console && npx playwright install chromium`.

```sh
make week3-gate PYTHON=.venv/bin/python
```

| Check | Initial result (2026-11-27) |
| --- | --- |
| Type generation drift and production build | Passed |
| Vitest client and query behavior | 4 passed |
| Python API/worker integration | 12 passed, including prior Week 1–2 suite |
| Playwright owner/browser replay | Passed: real API/database draft, lost response retry with identical key and single persisted ID, reload, reopen edit, actual Week 2 worker, abstention, artifact download, viewer isolation |
| Playwright admin workload lifecycle | Passed: register, freshness update, retirement |
| SQL and directory contract verification | Passed against fresh disposable databases, including sealed denominator and rejection of observations after retirement |
| OpenAPI and manifest checks | 58 operations, 15 manifest fixture pairs verified |

Browser scenarios passed in separate runs during initial Week 3 acceptance. The owner run recorded `.graft-evidence/week3/resolved-preview.png`. After hardening, both Chromium scenarios passed in a single run with the current Maven and JDK. The console production build and all six Vitest checks passed. Test artifacts and build outputs are gitignored. CI now enrolls generated evidence and runs both the worker and Chromium gates with dedicated fixture database roles.

## Open gates and Week 4

- Week 2 real independent migration, qualified isolated runner and actual staging rollout still require authorized source, environment and operator evidence. No production coverage or GitHub integration was claimed.
- Week 4: replace development identity switch with enterprise OIDC and tenant selection; connect settings/member/installation/repository grant screens, GitHub App onboarding and signed webhook ingestion. Replace the recorded seed provider and local artifact storage with authorized provider/broker adapters.
- Later Week 5: attempt artifacts, orchestration and campaign activation. The console does not implement these before their server contracts are available.
- The console supports the recorded fixture and local session mode. Editing a draft preserves its requested fix criteria. The bounded worker supports its built-in criteria and whole-file seed selections.
