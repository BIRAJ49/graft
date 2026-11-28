# Week 8 prompt — Evidence exports and independent shadow evaluation

## Prompt

Train Graft's patch-transfer model on an independent track. Use Python and PyArrow/Parquet. Track experiments in MLflow. Begin with a calibrated tabular or shallow neural ranker on typed features. Use PyTorch if the chosen model calls for it. Start from the [model architecture](../model.md), [worker contract](../contracts/work-message.schema.json), and Week 2 baseline and data manifest. Use independently reviewed examples and tenant feedback with the required training rights. Assign an evidence engineer to the export lane and an ML engineer to independent shadow evaluation. Week 9 operations can proceed while training and evaluation run.

**API operations** — `captureEvidence`, `listSnapshots`, `getEvidence`, `listEvidenceSigningKeys`, `changeCampaign`

**Target directories** — `ml`, `services/worker`.

### Build

1. Validate dataset lineage and remove near-duplicate migrations, forks, and copied templates across splits. Produce training, calibration and held-out sets by project family and time. Include matched edits, same-library lookalikes, and ambiguous bindings. Record enough evidence to reproduce labels. Keep synthetic-only results identifiable.
2. Train a self-hosted ranker on typed argument bindings and abstention. Start with the small licensed corpus and create counterfactuals from independently grouped cases. Compare to a same-type identifier-and-scope baseline. Keep deterministic candidate enumeration and route incomplete context to review. Log data, features, tool versions, configuration and output digests.
3. Compare against the version-only and deterministic typed-rule baselines at the same review budget. Measure applicable-target recall, accepted repairs, abstentions, test passes, semantic mistakes, and reviewer rework. Report sample sizes and uncertainty per operation family and keep calibration separate from final evaluation.
4. Package signed [model bundles](../contracts/manifests/model-bundle.schema.json) and register approval or withdrawal through the operator release process. Serve local inference from immutable, tenant-scoped inputs. Connect the model to Week 5 in shadow mode and verify deterministic code edits using the same verifier.
5. Record an approval or shadow-only decision for each operation family. Demonstrate withdrawal and rollback. Escalate sparse, ambiguous or semantically unsafe cases to maintainer review and document the data improvements needed.

6. In the export lane, implement capture, listing, authorized download, key discovery, closure and reopen. Reconcile signed counts with the complete sealed inventory, and finalize the signature once for the exact payload digest. Verify the DSSE export with an independent verifier.

### Acceptance

- A reproducible command trains real weights and runs a held-out comparison. The scorecard names the dataset provenance, measured outcomes, and evidence needed for promotion.
- The inference service produces a typed edit plan or a reasoned abstention. Unsupported bundles and stale inputs are rejected. Withdrawing a bundle prevents further use for publication.
- Record a separate promotion decision for each operation family. A shadow-only decision keeps that family's pilot path on the typed-rule baseline and records the next evidence needed for promotion.

- An authorized consumer verifies a signed report. A later rollback or trust change updates the live view and can reopen the campaign. The earlier signed bytes and signing metadata remain unchanged.

### Handoff

Record the dataset manifest, exact training/evaluation commands, scorecard, signed bundle references and promotion decision for [Week 9](week-09-production-operations.md).
