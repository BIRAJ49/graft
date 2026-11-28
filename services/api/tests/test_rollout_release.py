"""Exercise signed rollout intake through independent signed evidence on recorded fixtures."""

from datetime import UTC, datetime
import os

import pytest
import rfc8785
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
from sqlalchemy import create_engine

from adapters import oidc
from adapters.recorded_publication import RecordedProvider
from domain import dsse
from domain.commands import digest
from services.api.builders import PAYLOAD_TYPE
from services.api.config import BuilderTrust, EvidenceAuthority, EvidenceSigningKey, postgres_url
from services.api.fixtures import FIXTURE_ISSUER, PRIMARY_TENANT
from services.api.reporting import EvidenceDatabase
from services.api.tests.helpers import _expect, _login
from services.api.tests.test_week6 import activate, env  # noqa: F401
from services.worker import evidence, publication, sign_exports, staging
from services.worker.verify_export import verify_export


def test_merge_attestation_canary_rollback_and_immutable_export(env):
    reporter_url = os.environ.get("GRAFT_REPORTER_DATABASE_URL")
    attester_url = os.environ.get("GRAFT_ATTESTER_DATABASE_URL")
    projector_url = os.environ.get("GRAFT_PROJECTOR_DATABASE_URL")
    signer_url = os.environ.get("GRAFT_EVIDENCE_SIGNER_DATABASE_URL")
    if not all([reporter_url, attester_url, projector_url, signer_url]):
        pytest.skip("Requires separate reporter, attester, projector and signer identities")
    client, _, publisher, root, result = env
    campaign, path = activate(env, checks=False, enrolled_workload=True)
    target = _expect(client.get(path + "/targets"), 200)["items"][0]
    workload = target["workloads"][0]["workload_id"]
    assert publication.reserve(publisher, PRIMARY_TENANT, root, campaign, 102, 1)
    assert publication.advance(publisher, PRIMARY_TENANT, root, campaign, 102, 1) == "open"
    attempt = _expect(client.get(path + "/targets/102/attempts/1"), 200)["pull_request"]
    merged = attempt["current_head_sha"]
    RecordedProvider(root, PRIMARY_TENANT, 102).close(attempt["publication_branch"], merged)
    assert publication.advance(publisher, PRIMARY_TENANT, root, campaign, 102, 1) == "merged"

    _login(client, "admin")
    repo = next(row for row in _expect(client.get("/v1/repositories"), 200)["items"] if row["repo_id"] == 102)
    builder_key = ed25519.Ed25519PrivateKey.generate()
    export_key = ed25519.Ed25519PrivateKey.generate()
    jwt_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    authority = EvidenceAuthority(tenant_id=PRIMARY_TENANT, issuer=FIXTURE_ISSUER,
                                  audience="graft-full-rollout", jwks=oidc.jwks(jwt_key))
    export_registry = EvidenceSigningKey(tenant_id=PRIMARY_TENANT, public_key=export_key.public_key().public_bytes_raw().hex(),
                                         status="active")
    policy = {
        "version": 1, "issuer": FIXTURE_ISSUER, "subject": "graft-fixture-builder", "audience": authority.audience,
        "slsa_builder_id": "https://graft.example.invalid/builder/local-fixture",
        "source_repository": "https://github.com/" + repo["full_name"], "workflow_path": ".github/workflows/build.yml",
        "allowed_ref_prefixes": ["refs/heads/main"], "build_type": "https://graft.example.invalid/build/fixture-v1",
        "module": "billing", "build_profile": result["profile"],
    }
    client.app.state.config = client.app.state.config.model_copy(update={
        "evidence_authorities": [authority],
        "builder_trust": [BuilderTrust(tenant_id=PRIMARY_TENANT, repo_id=102, policy=policy,
                                      public_keys=[builder_key.public_key().public_bytes_raw().hex()])],
        "evidence_signing_keys": [export_registry], "evidence_export_directory": root,
    })
    c_state = client.app.state
    reporter = EvidenceDatabase("graft_reporter", reporter_url)
    attester = EvidenceDatabase("graft_attester", attester_url)
    signer = EvidenceDatabase("graft_signer", signer_url)
    projector = create_engine(postgres_url(projector_url))
    c_state.reporter_db.close()
    c_state.attester_db.close()
    c_state.reporter_db, c_state.attester_db = reporter, attester

    def bearer(kind, resource, subject, suffix=""):
        now = int(datetime.now(UTC).timestamp())
        token = oidc.sign({
            "iss": authority.issuer, "sub": subject, "iat": now, "exp": now + 120,
            "aud": f"{authority.audience}/{PRIMARY_TENANT}/{kind}/{resource}{suffix}",
        }, jwt_key)
        return {"Authorization": f"Bearer {token}"}

    def status():
        target = next(row for row in _expect(client.get(path + "/targets"), 200)["items"] if row["repo_id"] == 102)
        return next(row["status"] for row in target["workloads"] if row["workload_id"] == workload)

    def observe(revision, digests, expected):
        body = {"generation": 1, "revision": revision, "observed_at": datetime.now(UTC).isoformat(),
                "observability": "complete", "active_artifact_digests": digests, "evidence_ref": "synthetic:serving"}
        _expect(client.post(f"/v1/workloads/{workload}/observations",
                            headers=bearer("reporter", workload, "demo-orders", "/1"), json=body), 201)
        assert evidence.drain(projector, PRIMARY_TENANT, recorded_root=root) >= 1
        assert status() == expected

    try:
        registration = _expect(client.post("/v1/builders", headers=_login(client, "admin"), json={
            "repo_id": 102, "issuer": FIXTURE_ISSUER, "subject": policy["subject"],
            "trust_policy_digest": digest(policy), "reason": "Enroll the synthetic Maven builder",
        }), 201, "BuilderRegistration")
        builder = registration["builder_id"]
        target = next(item for item in result["targets"] if item["repo_id"] == 102)
        images = []
        for name, source in (("base", target["base_sha"]), ("transferred", merged)):
            build = target["builds"][name]
            image = staging.fixture_image(root, build)
            images.append(image)
            body, _ = staging.statement(root, image, source, build, result["profile"])
            definition = body["predicate"]["buildDefinition"]
            definition["externalParameters"].update(repository=policy["source_repository"], workflow_path=policy["workflow_path"])
            next(item for item in definition["resolvedDependencies"] if item["name"] == "source")["uri"] = policy["source_repository"]
            envelope = dsse.sign(PAYLOAD_TYPE, rfc8785.dumps(body), builder_key)
            _expect(client.post("/v1/build-attestations", headers=bearer("builder", builder, policy["subject"]),
                                json={"repo_id": 102, "builder_id": builder, "envelope": envelope}), 201)
        assert evidence.drain(projector, PRIMARY_TENANT, recorded_root=root) >= 2
        tenant_owner = _login(client)
        checks = _expect(client.get(path + f"/targets/102/workloads/{workload}/assessments"), 200)["items"]
        assert {check["artifact_digest"]: check["result"] for check in checks} == {
            images[0]: "absent", images[1]: "present",
        }
        assert status() == "unknown"
        old, fixed = images
        observe(10001, [old], "pending")
        observe(10002, [old, fixed], "partial")
        observe(10003, [fixed], "fixed")

        active = _expect(client.get(path), 200)
        closed = _expect(client.post(path + "/actions", headers=tenant_owner, json={
            "action": "close", "expected_revision": active["revision"], "reason": "All serving images are patched",
        }), 200)
        assert closed["state"] == "closed"
        assert sign_exports.drain(signer, PRIMARY_TENANT, root, export_key) >= 1
        snapshot = _expect(client.get(path + "/evidence"), 200, "Snapshot")
        signed = _expect(client.get(snapshot["download_url"]), 200)
        keys = _expect(client.get("/v1/evidence/signing-keys"), 200)["keys"]
        assert verify_export(signed, keys, snapshot["payload_digest"])["counts"]["fixed"] == 1

        observe(10004, [old], "regressed")
        assert _expect(client.get(path), 200)["state"] == "active"
        assert _expect(client.get(snapshot["download_url"]), 200) == signed
        _expect(client.post(f"/v1/builders/{builder}/revocations", headers=_login(client, "admin"),
                            json={"reason": "Retire synthetic trust"}), 200)
        assert status() == "unknown"
    finally:
        signer.close()
        projector.dispose()
