import copy
import json

import pytest
import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from domain import dsse
from domain.artifacts import sha
from services.api.builders import PAYLOAD_TYPE, verify_build
from services.api.contracts import CONTRACTS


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
