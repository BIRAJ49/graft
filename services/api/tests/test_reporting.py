from datetime import UTC, datetime, timedelta
import os
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import pytest

from adapters import oidc
from domain.commands import Problem, digest
from services.api.app import create_app
from services.api.config import EvidenceAuthority
from services.api.evidence_identity import authenticate
from services.api.fixtures import FIXTURE_ISSUER, ORDERS_WORKLOAD, PRIMARY_TENANT
from services.api.tests.helpers import _expect, _login


@pytest.fixture
def authority():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    config = EvidenceAuthority(
        tenant_id=PRIMARY_TENANT, issuer=FIXTURE_ISSUER,
        audience="graft-ci-evidence", jwks=oidc.jwks(key),
    )
    return config, key


def token(authority, workload_id=ORDERS_WORKLOAD, generation=1, subject="demo-orders", **fields):
    binding, key = authority
    now = int(datetime.now(UTC).timestamp())
    claims = {
        "iss": binding.issuer,
        "sub": subject,
        "aud": f"{binding.audience}/{binding.tenant_id}/reporter/{workload_id}/{generation}",
        "iat": now,
        "exp": now + 120,
        **fields,
    }
    return {"Authorization": f"Bearer {oidc.sign(claims, key)}"}


def test_reporter_tokens_are_resource_and_generation_bound(authority):
    config = type("Config", (), {"evidence_authorities": [authority[0]]})()
    headers = token(authority)
    identity = authenticate(config, headers["Authorization"], "reporter", ORDERS_WORKLOAD, 1)
    assert identity.subject == "demo-orders"
    assert identity.tenant_id == PRIMARY_TENANT
    for invalid, workload_id, generation in [
        (headers, uuid4(), 1), (headers, ORDERS_WORKLOAD, 2),
        (token(authority, exp=0), ORDERS_WORKLOAD, 1),
        (token(authority, iss="https://untrusted.example"), ORDERS_WORKLOAD, 1),
    ]:
        with pytest.raises(Problem) as error:
            authenticate(config, invalid["Authorization"], "reporter", workload_id, generation)
        assert error.value.status == 401


def test_reporting_handover_and_canonical_receipts(config, authority):
    if not (url := os.environ.get("GRAFT_REPORTER_DATABASE_URL")):
        pytest.skip("Requires a dedicated Graft reporter login")
    settings = config.model_copy(update={
        "reporter_database_url": type(config.database_url)(url), "evidence_authorities": [authority[0]],
    })
    with TestClient(create_app(settings)) as client:
        command = _login(client, "admin")
        workloads = _expect(client.get("/v1/workloads"), 200, "WorkloadPage")["items"]
        orders = next(item for item in workloads if item["id"] == str(ORDERS_WORKLOAD))
        registered = _expect(client.post("/v1/workloads", headers=command, json={
            "repo_id": orders["repo_id"], "service": f"reporting-test-{uuid4()}",
            "environment": "staging", "reporter_identity": "demo-orders", "max_age_seconds": 600,
            "reporter_issuer": FIXTURE_ISSUER, "build_module": orders["build_module"],
            "build_profile_digest": orders["build_profile_digest"],
        }), 201, "Workload")
        workload_id = registered["id"]
        root = f"/v1/workloads/{workload_id}"
        now = datetime.now(UTC) - timedelta(seconds=5)
        first = {
            "generation": 1, "revision": 1, "observed_at": now.isoformat(),
            "active_artifact_digests": ["sha256:" + "a" * 64, "sha256:" + "b" * 64],
            "observability": "complete", "evidence_ref": "fixture:active-set",
        }
        headers = token(authority, workload_id=workload_id)
        _expect(client.post(root + "/observations", headers=headers, json=first), 201, "ObservationReceipt")
        duplicate = {**first, "active_artifact_digests": list(reversed(first["active_artifact_digests"]))}
        assert _expect(client.post(root + "/observations", headers=headers, json=duplicate), 200)["replayed"]
        conflict = {**first, "active_artifact_digests": first["active_artifact_digests"][:1]}
        _expect(client.post(root + "/observations", headers=headers, json=conflict), 409)
        beat = {"generation": 1, "revision": 1, "observed_at": (now + timedelta(seconds=1)).isoformat(),
                "active_set_digest": digest(first["active_artifact_digests"])}
        assert not _expect(client.post(root + "/heartbeats", headers=headers, json=beat), 200)["replayed"]
        assert _expect(client.post(root + "/heartbeats", headers=headers, json=beat), 200)["replayed"]
        command = _login(client, "admin")
        changed = _expect(client.put(root + "/reporter", headers=command, json={
            "expected_generation": 1, "new_reporter_identity": "demo-orders-next",
            "new_reporter_issuer": FIXTURE_ISSUER, "reason": "Rotate reporter",
        }), 200, "Workload")
        assert changed["generation"] == 2
        _expect(client.post(root + "/observations", headers=headers, json=first), 404)
        second = {**first, "generation": 2, "observability": "unknown", "active_artifact_digests": []}
        replacement = token(authority, workload_id=workload_id, generation=2, subject="demo-orders-next")
        _expect(client.post(root + "/observations", headers=replacement, json=second), 201)
        _expect(client.post(root + "/heartbeats", headers=replacement, json={**beat, "generation": 2}), 409)
