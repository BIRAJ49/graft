# Architecture decisions

| Decision | Reason | Consequence and acceptance |
| --- | --- | --- |
| D01. Scope and engine are immutable after activation | Reviewers need a repeatable approval boundary and denominator. | Pin the engine separately from tenant settings. Use the [retry and supersession table](workflow.md#9-retry-and-supersession) and test stale preview rejection. |
| D02. Keep raw receipts and compact campaign evidence on separate lifecycles | Assessments and trust may change after raw receipts age out. | Archive the digest set and original observation identity before deletion. Recompute qualifying history with current proof. Verify correction, retention, and later revocation in the [SQL suite](contracts/coverage-cases.sql). |
| D03. Use explicit authorization views | Maintainers can review their targets without access to the seed repository. | Share filtered summaries and gate full seed detail on the seed grant. Exercise the two-role fixture and grant revocation in [acceptance](acceptance.md). |
| D04. Put recovery authority outside the cell restore path | An older cell backup can predate a tenant deletion or writer promotion. | The broker checks the [directory epoch](directory.sql) before publication. Exercise fencing, restoration and purge in a pilot cell. |
| D05. Qualify artifact and serving proof before the UI milestone | Compile success and a source checkout do not establish what is deployed. | Run the [Maven-to-OCI and serving replay](build-and-rollout.md) in Week 2. Include a fixed source checkout with stale packaged bytes. |
