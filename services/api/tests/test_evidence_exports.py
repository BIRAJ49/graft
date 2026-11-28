import copy
import json

import pytest
import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from adapters import oidc
from domain.artifacts import sha
from services.api.contracts import CONTRACTS
from services.api.snapshots import counts_for
from services.worker.sign_exports import sign_snapshot
from services.worker.verify_export import verify_export


def test_signed_export_preserves_coverage_and_rejects_tampering():
    fixtures = json.loads((CONTRACTS / "fixtures/manifests.json").read_text())
    snapshot = fixtures["evidence-snapshot"]["valid"]
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw()
    snapshot["signing_key_id"] = sha(public)
    snapshot["counts"] = counts_for(snapshot["workloads"], snapshot["unmapped_repo_ids"], snapshot["unmapped_workloads"])
    body = rfc8785.dumps(snapshot)
    digest = sha(body)
    artifact = json.loads(sign_snapshot(body, digest, key))
    keys = [{"kid": sha(public), "status": "retired", "x": oidc.b64(public)}]
    assert verify_export(artifact, keys, digest) == snapshot
    with pytest.raises(ValueError, match="revoked"):
        verify_export(artifact, [{**keys[0], "status": "revoked"}], digest)
    tampered = copy.deepcopy(artifact)
    tampered["payload"] = oidc.b64(b"{}") + "="
    with pytest.raises((ValueError, InvalidSignature)):
        verify_export(tampered, keys, digest)
    with pytest.raises(ValueError, match="match"):
        sign_snapshot(body, sha(b"another snapshot"), key)


def test_export_counts_named_and_repository_gaps_once():
    workloads = [
        {"repo_id": 1, "workload_id": "orders", "disposition": "in_scope", "status": "fixed"},
        {"repo_id": 2, "workload_id": "ledger", "disposition": "excluded", "status": "unknown"},
        {"repo_id": 3, "workload_id": "billing", "disposition": "in_scope", "status": "regressed"},
    ]
    gaps = [{"repo_id": 1, "inventory_key": "orders-canary", "environment": "staging"}]
    assert counts_for(workloads, [4], gaps) == {
        "denominator": 5, "fixed": 1, "unaffected": 0, "excluded": 1, "unresolved": 3,
    }
    with pytest.raises(ValueError, match="Overlapping"):
        counts_for(workloads, [1], gaps)
