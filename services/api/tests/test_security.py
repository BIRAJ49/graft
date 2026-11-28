"""Regression tests for the local API and evidence trust boundaries."""

from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from domain.artifacts import read_blob, sha, store_blob
from domain.commands import digest
from services.api.fixtures import FIXTURE_ISSUER
from services.api.tests.helpers import _expect, _login
from services.worker.pins import tool_environment
from services.worker.replay import manifest_validator
from services.worker.staging import sign_statement, verify_statement


def test_fixture_sign_in_is_loopback_only(client):
    payload = {"fixture": "admin"}
    denied = _expect(
        client.post(
            "/dev/session", json=payload, headers={"Host": "elsewhere.invalid"}
        ),
        403,
        "Error",
    )
    assert denied["code"] == "fixture_origin_denied"
    denied = _expect(
        client.post(
            "/dev/session",
            json=payload,
            headers={"Origin": "https://elsewhere.invalid"},
        ),
        403,
        "Error",
    )
    assert denied["code"] == "fixture_origin_denied"
    _expect(
        client.post(
            "/dev/session",
            content='{"fixture":"admin"}',
            headers={"Content-Type": "text/plain"},
        ),
        415,
        "Error",
    )
    okay = client.post(
        "/dev/session", json=payload, headers={"Origin": "http://testserver"}
    )
    assert okay.status_code == 200
    assert "HttpOnly" in okay.headers["Set-Cookie"]
    assert okay.headers["Referrer-Policy"] == "no-referrer"


def test_registry_validates_references_and_reauthorizes_replays(client):
    headers = _login(client, "admin")
    profile_path = "/v1/repositories/102/build-profiles"
    profile = _expect(client.get(profile_path), 200, "BuildProfilePage")["items"][0]
    invalid_profile = {**profile["manifest"], "reactor_root": "../outside"}
    response = client.post(
        profile_path,
        headers=headers,
        json={"digest": digest(invalid_profile), "manifest": invalid_profile},
    )
    assert _expect(response, 422, "Error")["code"] == "invalid_profile_path"

    policy_path = "/v1/package-policies"
    policy = _expect(client.get(policy_path), 200, "PackagePolicyPage")["items"][0][
        "manifest"
    ]
    invalid_policy = {
        **policy,
        "routes": [
            dict(
                group_prefix="example",
                mirror_id="unregistered",
                required_access="public",
            )
        ],
    }
    response = client.post(
        policy_path,
        headers=headers,
        json={"digest": digest(invalid_policy), "manifest": invalid_policy},
    )
    assert _expect(response, 422, "Error")["code"] == "invalid_mirror_route"

    profile_headers = {**headers, "Idempotency-Key": str(uuid4())}
    _expect(
        client.post(profile_path, headers=profile_headers, json=profile),
        201,
        "BuildProfile",
    )
    grant_path = "/v1/repositories/102/grants"
    grant = {
        "issuer": FIXTURE_ISSUER,
        "subject": "tenant-admin",
        "reason": "Fixture grant replay test",
    }
    try:
        _expect(
            client.put(grant_path, headers=headers, json={**grant, "level": "revoke"}),
            200,
            "GrantResult",
        )
        _expect(
            client.post(profile_path, headers=profile_headers, json=profile),
            404,
            "Error",
        )
    finally:
        _expect(
            client.put(
                grant_path,
                headers={**headers, "Idempotency-Key": str(uuid4())},
                json={**grant, "level": "manage"},
            ),
            200,
            "GrantResult",
        )


def test_blob_reader_checks_name_type_size_and_digest(tmp_path):
    key = store_blob(tmp_path, b'{"fixture":true}')
    assert read_blob(tmp_path, key) == b'{"fixture":true}'
    with pytest.raises(ValueError):
        read_blob(tmp_path, key, max_bytes=2)
    with pytest.raises(ValueError):
        read_blob(tmp_path, "sha256:../../fixture")
    link = sha(b"fixture file")
    (tmp_path / link[7:]).symlink_to(tmp_path / key[7:])
    with pytest.raises(OSError):
        read_blob(tmp_path, link)
    (tmp_path / key[7:]).write_bytes(b"changed")
    with pytest.raises(ValueError):
        read_blob(tmp_path, key)


def test_tool_environment_does_not_copy_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("GRAFT_WORKER_DATABASE_URL", "fixture")
    monkeypatch.setenv("GRAFT_APPROVER_DATABASE_URL", "fixture")
    monkeypatch.setenv("GITHUB_TOKEN", "fixture")
    monkeypatch.setenv("JAVA_TOOL_OPTIONS", "fixture")
    env = tool_environment(tmp_path / "jdk/bin/java", tmp_path)
    assert set(env) == {"PATH", "HOME", "JAVA_HOME", "LC_ALL", "TZ", "MAVEN_SKIP_RC"}


def test_provenance_requires_the_configured_signer_and_signed_bytes(tmp_path):
    # The format check runs after signature verification.
    import json

    from services.api.contracts import CONTRACTS

    fixture = json.loads((CONTRACTS / "fixtures/manifests.json").read_text())[
        "maven-oci-build"
    ]["valid"]
    assert manifest_validator("maven-oci-build").is_valid(fixture)
    key = Ed25519PrivateKey.generate()
    signed = sign_statement(tmp_path, fixture, key)
    assert verify_statement(tmp_path, signed, key.public_key()) == fixture
    with pytest.raises(ValueError, match="Untrusted"):
        verify_statement(tmp_path, signed, Ed25519PrivateKey.generate().public_key())
    envelope = json.loads(read_blob(tmp_path, signed))
    envelope["payload"] = "e30="
    unsigned_update = store_blob(tmp_path, json.dumps(envelope).encode())
    from cryptography.exceptions import InvalidSignature

    with pytest.raises(InvalidSignature):
        verify_statement(tmp_path, unsigned_update, key.public_key())
