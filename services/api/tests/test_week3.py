"""Week 3 routes against PostgreSQL, including artifact and retirement boundaries."""

import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from services.api.app import create_app
from services.api.database import execute
from services.api.session import COOKIE_NAME
from services.api.tests.helpers import _draft, _expect, _login


def test_recorded_seed_and_workload_crud(client):
    _login(client, "viewer")
    _expect(client.get("/v1/repositories/101/pull-requests/7/seed"), 404)
    visible = _expect(client.get("/v1/workloads?state=all"), 200, "WorkloadPage")
    assert all(w["repo_id"] == 102 for w in visible["items"])
    headers = _login(client)
    seed = _expect(
        client.get("/v1/repositories/101/pull-requests/7/seed"), 200, "SeedCandidate"
    )
    assert (
        seed["complete"]
        and len(seed["files"]) == 2
        and all(f["hunk_digests"] for f in seed["files"])
    )
    _expect(client.get("/v1/repositories/101/pull-requests/8/seed"), 404)
    profile = _expect(
        client.get("/v1/repositories/102/build-profiles"), 200, "BuildProfilePage"
    )["items"][0]
    p = dict(
        repo_id=102,
        service="week3-" + uuid4().hex,
        environment="test",
        reporter_identity="local-test",
        reporter_issuer="https://reporter.example.invalid",
        max_age_seconds=300,
        build_module=profile["manifest"]["modules"][0],
        build_profile_digest=profile["digest"],
    )
    _expect(client.post("/v1/workloads", json=p, headers=headers), 403)
    headers = _login(client, "admin")
    invalid = {**p, "build_module": "not-registered"}
    _expect(client.post("/v1/workloads", json=invalid, headers=headers), 422)
    headers["Idempotency-Key"] = str(uuid4())
    w = _expect(client.post("/v1/workloads", json=p, headers=headers), 201, "Workload")
    assert (
        _expect(client.post("/v1/workloads", json=p, headers=headers), 201, "Workload")
        == w
    )
    path = "/v1/workloads/" + w["id"]
    headers["Idempotency-Key"] = str(uuid4())
    changed = _expect(
        client.patch(
            path,
            json={"expected_revision": 1, "reason": "test", "max_age_seconds": 600},
            headers=headers,
        ),
        200,
        "Workload",
    )
    assert changed["max_age_seconds"] == 600 and changed["config_revision"] == 2
    headers["Idempotency-Key"] = str(uuid4())
    _expect(
        client.patch(
            path,
            json={"expected_revision": 1, "reason": "stale", "max_age_seconds": 60},
            headers=headers,
        ),
        409,
    )
    # Freeze a scope in the disposable DB using the existing SQL contract; activation HTTP is later scope.
    headers = _login(client)
    draft = _draft(client)
    draft["scope"] = draft["scope"][:1]
    draft["scope"][0]["workload_ids"] = [w["id"]]
    draft["scope"][0]["expected_workloads"] = [
        dict(
            inventory_key=w["service"],
            environment=w["environment"],
            workload_id=w["id"],
        )
    ]
    c = _expect(
        client.post("/v1/campaigns", json=draft, headers=headers), 201, "Campaign"
    )
    claims = client.app.state.tokens.authenticate(client.cookies.get(COOKIE_NAME))
    ev = "sha256:" + "c" * 64
    with client.app.state.db.transaction(claims, write=True) as (conn, _):
        execute(
            conn,
            """UPDATE campaign SET seed_before=:before,seed_after=:after,preview_digest=:ev,
          preview_manifest_ref='week3-retirement-fixture',preview_evaluator_bundle=(SELECT bundle_digest FROM bundle_approval
          WHERE purpose='evaluator' AND manifest_ref='fixture:signed-bundles/evaluator/manifest'),
          preview_summary=CAST(:summary AS jsonb),fix_criteria='{}',fix_criteria_digest=:ev WHERE campaign_id=:id""",
            before="a" * 40,
            after="b" * 40,
            ev=ev,
            summary='{"repositories":1,"workloads":1,"unmapped_repositories":0,"estimated_sandbox_minutes":0}',
            id=c["id"],
        )
        execute(
            conn,
            """INSERT INTO campaign_scope(tenant_id,campaign_id,scope_digest,manifest_ref,evaluator_bundle,engine_kind,
          engine_bundle,fix_criteria,fix_criteria_digest) SELECT tenant_id,campaign_id,preview_digest,preview_manifest_ref,
          preview_evaluator_bundle,selected_engine_kind,selected_engine_bundle,fix_criteria,fix_criteria_digest FROM campaign WHERE campaign_id=:id""",
            id=c["id"],
        )
        execute(
            conn, "UPDATE campaign SET state='active' WHERE campaign_id=:id", id=c["id"]
        )
    headers = _login(client, "admin")
    retired = _expect(
        client.post(
            path + "/retirement",
            json={"expected_revision": 2, "reason": "decommissioned"},
            headers=headers,
        ),
        200,
        "Workload",
    )
    assert retired["state"] == "retired"
    headers["Idempotency-Key"] = str(uuid4())
    _expect(
        client.patch(
            path,
            json={"expected_revision": 3, "reason": "test", "max_age_seconds": 300},
            headers=headers,
        ),
        409,
    )
    targets = _expect(
        client.get("/v1/campaigns/" + c["id"] + "/targets"), 200, "TargetPage"
    )["items"]
    assert (
        targets[0]["workload_ids"] == [w["id"]]
        and targets[0]["workloads"][0]["status"] == "unknown"
    )
    assert targets[0]["workloads"][0]["workload_state"] == "retired"
    assert not any(
        x["id"] == w["id"]
        for x in _expect(client.get("/v1/workloads"), 200, "WorkloadPage")["items"]
    )
    assert any(
        x["id"] == w["id"]
        for x in _expect(
            client.get("/v1/workloads?state=retired"), 200, "WorkloadPage"
        )["items"]
    )


def test_preview_download(config):
    evidence = os.environ.get("GRAFT_EVIDENCE_DIRECTORY")
    if not evidence:
        pytest.skip("Requires Week 2 evidence")
    import json

    demo = json.loads((Path(evidence) / "demo.json").read_text())
    cid = demo["campaign"]["id"]
    digest = demo["campaign"]["preview_digest"]
    path = f"/v1/campaigns/{cid}/targets/103/preview-artifacts/failure_report?preview_digest={digest}"
    with TestClient(
        create_app(
            config.model_copy(update={"preview_evidence_directory": Path(evidence)})
        )
    ) as client:
        _login(client)
        link = _expect(client.get(path), 200, "ArtifactLink")
        response = client.get(link["download_url"])
        assert response.status_code == 200
        import hashlib

        assert (
            "sha256:" + hashlib.sha256(response.content).hexdigest() == link["digest"]
        )
        _expect(client.get(path.replace(digest, "sha256:" + "0" * 64)), 409)
        _login(client)
        _expect(client.get(link["download_url"]), 404)
        _expect(client.get(path), 200, "ArtifactLink")
        _login(client, "viewer")
        _expect(client.get(path), 404)
        _expect(client.get(link["download_url"]), 404)
