import copy
import json
import os
from datetime import UTC, datetime

import pytest
import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from adapters import oidc
from domain import dsse
from domain.artifacts import sha
from domain.commands import digest
from services.api.app import create_app
from services.api.builders import PAYLOAD_TYPE, verify_build
from services.api.config import BuilderTrust, EvidenceAuthority
from services.api.contracts import CONTRACTS
from services.api.fixtures import FIXTURE_ISSUER, PRIMARY_TENANT
from services.api.tests.helpers import _expect, _login


@pytest.fixture
def signed_build():
    fixtures = json.loads((CONTRACTS / "fixtures/manifests.json").read_text())
    statement = fixtures["maven-oci-build"]["valid"]
    definition = statement["predicate"]["buildDefinition"]
    params = definition["externalParameters"]
    params["workflow_path"] = ".github/workflows/build.yml"
    policy = {
        "slsa_builder_id": statement["predicate"]["runDetails"]["builder"]["id"],
        "build_type": definition["buildType"],
        "source_repository": params["repository"],
        "workflow_path": params["workflow_path"],
        "module": params["module"],
        "build_profile": params["build_profile"],
        "allowed_ref_prefixes": [params["ref"]],
    }
    key = Ed25519PrivateKey.generate()
    return statement, policy, key


def test_attestation_binds_signature_to_registered_policy(signed_build):
    statement, policy, key = signed_build
    envelope = dsse.sign(PAYLOAD_TYPE, rfc8785.dumps(statement), key)
    public = key.public_key().public_bytes_raw()
    reference = verify_build(envelope, policy, [public.hex()], [sha(public)])
    assert reference["artifact"] == "sha256:" + statement["subject"][0]["digest"]["sha256"]
    assert reference["source"] == statement["predicate"]["buildDefinition"]["resolvedDependencies"][0]["digest"]["gitCommit"]
    with pytest.raises(ValueError, match="Unregistered"):
        verify_build(envelope, policy, [public.hex()], [])
    wrong = {**policy, "workflow_path": ".github/workflows/untrusted.yml"}
    with pytest.raises(ValueError, match="policy"):
        verify_build(envelope, wrong, [public.hex()], [sha(public)])
    forged = copy.deepcopy(envelope)
    forged["signatures"][0]["sig"] = envelope["signatures"][0]["sig"].replace(
        envelope["signatures"][0]["sig"][0], "A" if envelope["signatures"][0]["sig"][0] != "A" else "B", 1
    )
    with pytest.raises(InvalidSignature):
        verify_build(forged, policy, [public.hex()], [sha(public)])


def test_builder_attestation_replay_and_revocation(config, signed_build):
    if not (url := os.environ.get("GRAFT_ATTESTER_DATABASE_URL")):
        pytest.skip("Requires a dedicated Graft attester login")
    statement, policy, signer = signed_build
    issuer_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    authority = EvidenceAuthority(tenant_id=PRIMARY_TENANT, issuer=FIXTURE_ISSUER,
                                  audience="graft-builder-test", jwks=oidc.jwks(issuer_key))
    settings = config.model_copy(update={
        "attester_database_url": type(config.database_url)(url), "evidence_authorities": [authority],
    })
    with TestClient(create_app(settings)) as http:
        headers = _login(http, "admin")
        account = next(row for row in _expect(http.get("/v1/repositories"), 200)["items"] if row["repo_id"] == 102)
        policy.update(version=1, subject="fixture-builder", audience=authority.audience,
                      issuer=authority.issuer, source_repository="https://github.com/" + account["full_name"],
                      build_profile=account["default_build_profile"])
        http.app.state.config = settings.model_copy(update={"builder_trust": [BuilderTrust(
            tenant_id=PRIMARY_TENANT, repo_id=102, policy=policy,
            public_keys=[signer.public_key().public_bytes_raw().hex()],
        )]})
        definition = statement["predicate"]["buildDefinition"]
        definition["externalParameters"].update(repository=policy["source_repository"], build_profile=policy["build_profile"])
        source = next(item for item in definition["resolvedDependencies"] if item["name"] == "source")
        source["uri"] = "git+" + policy["source_repository"]
        builder = _expect(http.post("/v1/builders", headers=headers, json={
            "repo_id": 102, "issuer": policy["issuer"], "subject": policy["subject"],
            "trust_policy_digest": digest(policy), "reason": "Enroll fixture",
        }), 201, "BuilderRegistration")["builder_id"]
        now = int(datetime.now(UTC).timestamp())
        token = oidc.sign({"iss": authority.issuer, "sub": policy["subject"], "iat": now, "exp": now + 120,
                           "aud": f"{authority.audience}/{PRIMARY_TENANT}/builder/{builder}"}, issuer_key)
        authorization = {"Authorization": "Bearer " + token}
        payload = {"repo_id": 102, "builder_id": builder, "envelope": dsse.sign(PAYLOAD_TYPE, rfc8785.dumps(statement), signer)}
        receipt = _expect(http.post("/v1/build-attestations", headers=authorization, json=payload), 201, "BuildReceipt")
        assert _expect(http.post("/v1/build-attestations", headers=authorization, json=payload), 200) == {**receipt, "replayed": True}
        headers = _login(http, "admin")
        _expect(http.post(f"/v1/builders/{builder}/revocations", headers=headers, json={"reason": "Withdraw fixture trust"}), 200)
        _expect(http.post("/v1/build-attestations", headers=authorization, json=payload), 404)
