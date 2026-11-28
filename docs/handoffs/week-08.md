# Week 8 signed exports and shadow evaluation

## Evidence exports

Apply `0013_evidence_exports`. Register tenant-tagged public keys in `GRAFT_EVIDENCE_SIGNING_KEYS` as objects with `tenant_id`, the raw Ed25519 `public_key` in hex, and `status` of `active`, `retired`, or `revoked`. Keep old verification keys available as retired keys after rotation. Configure `GRAFT_EVIDENCE_EXPORT_DIRECTORY` as the shared export store with API read access and signer write access.

Run `python -m services.worker.sign_exports --tenant <tenant-id>` as the dedicated `graft_signer` database login. The process takes its connection from `GRAFT_EVIDENCE_SIGNER_DATABASE_URL` and loads an owner-only 32-byte Ed25519 key from the file designated by `GRAFT_EVIDENCE_SIGNING_KEY_FILE`. The API needs the public key and a read-only export mount. An export is signed only for the digest and key chosen at capture.

Capture a snapshot at the current campaign revision, then read its download URL after signing. Export reads check access to the seed and every target. Verify downloaded bytes with `python -m services.worker.verify_export report.dsse.json trusted-signing-keys.json --digest <sha256>` using trusted key metadata. Use the API's signing-key discovery to obtain the public key set through the tenant's authenticated channel.

A close action captures a snapshot only when the sealed inventory has no unresolved coverage. The projector periodically reopens closed campaigns when a rollback, freshness expiry, exclusion expiry or trust withdrawal invalidates coverage. Earlier exports remain immutable.

## Self-hosted shadow ranker

```sh
python -m ml.fixture /tmp/graft-fictional-cases.jsonl
python -m ml.train /tmp/graft-fictional-cases.jsonl --output /tmp/graft-ranker
```

The trainer checks rights and review references, time-ordered splits, and leakage across project families, migration clusters, and fingerprints. It learns portable logistic weights, calibrates abstention on a separate split, and compares the held-out ranker against identifier, typed-rule, and version-only baselines at one proposal per case. Install `ml/requirements.txt` in the training environment to use `--track` for Parquet lineage and local experiment artifacts. See [Arrow Parquet documentation](https://arrow.apache.org/docs/python/parquet.html) and [MLflow tracking](https://mlflow.org/docs/latest/tracking/tracking-api/).

Use `python -m ml.bundle --run-directory <run> --evidence-directory <store> --key-file <operator-key>` to package an immutable signed bundle. The release operator approves it through the existing catalog and a campaign pins it as its shadow ranker. The recorded verification worker appends an isolated shadow result to its attempt receipt. Candidate scoring leaves deterministic plans and publication authority with the baseline. Withdrawal stops further shadow inference.

The checked-in fixture demonstrates reproducibility. Independent licensed or consented labels, maintainer review, and staged measurements are required for a model promotion decision.
