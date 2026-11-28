"""Development registry and revision-checked preview integration."""

import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine

from domain.commands import digest
from services.api.config import postgres_url
from services.api.database import execute
from services.api.tests.helpers import _expect, _login
from services.worker.gate import prepare_draft
from services.worker.preview import publish, release, renew, snapshot, transaction


def test_registry(client):
    _login(client, "viewer")
    _expect(client.get("/v1/package-policies"), 403)
    _expect(client.get("/v1/repositories/102/build-profiles"), 200, "BuildProfilePage")
    headers = _login(client, "admin")
    policies = _expect(client.get("/v1/package-policies"), 200, "PackagePolicyPage")
    payload = policies["items"][0]
    _expect(
        client.post("/v1/package-policies", json=payload, headers=headers),
        201,
        "PackagePolicy",
    )
    profile = _expect(
        client.get("/v1/repositories/102/build-profiles"), 200, "BuildProfilePage"
    )["items"][0]
    headers["Idempotency-Key"] = str(uuid4())
    _expect(
        client.post(
            "/v1/repositories/102/build-profiles", json=profile, headers=headers
        ),
        201,
        "BuildProfile",
    )


def test_preview_persistence_and_stale_revision(client):
    url = os.environ.get("GRAFT_WORKER_DATABASE_URL")
    result_path = os.environ.get("GRAFT_REPLAY_RESULT")
    if not url or not result_path:
        pytest.skip("Requires a local worker login and actual replay result")
    result = json.loads(Path(result_path).read_text())
    output = Path(os.environ["GRAFT_EVIDENCE_DIRECTORY"])
    engine = create_engine(postgres_url(url))
    try:
        payload, csrf = prepare_draft(client, result, output)
        headers = {"X-CSRF-Token": csrf, "Idempotency-Key": str(uuid4())}
        campaign = _expect(
            client.post("/v1/campaigns", json=payload, headers=headers), 201, "Campaign"
        )
        cid = UUID(campaign["id"])
        path = "/v1/campaigns/" + str(cid)
        assert campaign["preview_state"] == "queued"
        snap = snapshot(engine, cid)
        assert _expect(client.get(path), 200)["preview_state"] == "running"
        headers["Idempotency-Key"] = str(uuid4())
        _expect(
            client.patch(
                path,
                json={**payload, "expected_revision": campaign["revision"]},
                headers=headers,
            ),
            200,
            "Campaign",
        )
        assert not publish(engine, snap, result, output)
        active = snapshot(engine, cid)
        assert active and snapshot(engine, cid) is None
        assert renew(engine, active)
        with transaction(engine) as conn:
            execute(
                conn,
                "UPDATE work_item SET lease_until=now()-interval '1 second' WHERE job_id=:id",
                id=active[0]["job_id"],
            )
        assert not publish(engine, active, result, output)
        recovered = snapshot(engine, cid)
        assert recovered and recovered[0]["lease_token"] != active[0]["lease_token"]
        assert not renew(engine, active)
        assert not publish(engine, active, result, output)
        assert publish(engine, recovered, result, output)
        assert snapshot(engine, cid) is None
        ready = _expect(client.get(path), 200, "Campaign")
        assert ready["preview_ready"] and ready["preview_state"] == "ready"
        assert ready["seed_before"] == result["seed_before"]
        criteria = _expect(
            client.get(path + "/preview/fix-criteria"), 200, "PreviewFixCriteria"
        )
        assert digest(criteria["fix_criteria"]) == ready["fix_criteria_digest"]
        targets = _expect(client.get(path + "/targets"), 200, "TargetPage")["items"]
        assert [t["decision"] for t in targets] == [
            "applicable",
            "needs_review",
            "already_fixed",
            "needs_review",
        ]
        headers["Idempotency-Key"] = str(uuid4())
        failed = _expect(
            client.post("/v1/campaigns", json=payload, headers=headers), 201
        )
        failure = snapshot(engine, UUID(failed["id"]))
        assert failure
        release(engine, failure, "unsupported_inputs", retry=False)
        assert (
            _expect(client.get("/v1/campaigns/" + failed["id"]), 200)["preview_state"]
            == "failed"
        )
        _login(client, "viewer")
        _expect(client.get(path + "/preview/fix-criteria"), 404)
    finally:
        engine.dispose()


def test_staging_receipts_and_corpus():
    from services.worker.corpus import inventory
    from services.worker.staging import replay_staging, serving_set

    path = os.environ.get("GRAFT_REPLAY_RESULT")
    if not path:
        pytest.skip("Requires actual pinned replay")
    result = json.loads(Path(path).read_text())
    output = Path(os.environ["GRAFT_EVIDENCE_DIRECTORY"])
    staging = replay_staging(output, result)
    assert staging["live_gate"] == "open"
    assert {c["scenario"]: c["status"] for c in staging["cases"]} == {
        "old_only": "pending",
        "canary": "partial",
        "terminating_old": "partial",
        "full_rollout": "fixed",
        "lost_watch": "unknown",
        "relist": "fixed",
        "rollback": "regressed",
        "stale_package": "unknown",
    }
    assert serving_set("service", [], [], "app", {}, complete=False) is None
    corpus = inventory(output, result)
    assert corpus["independent_reviewed_examples"] == []
    assert not corpus["training_eligible"]
    assert all(not item["independent"] for item in corpus["fixture_only_examples"])


def test_cache_and_toolchain_digest_guards(tmp_path):
    from services.worker.pins import archive, tree_digest, unpack

    source = tmp_path / "source"
    source.mkdir()
    (source / "demo.jar").write_bytes(b"demo")
    (source / "_remote.repositories").write_text("# timestamp\ndemo.jar>central=\n")
    output = tmp_path / "out"
    output.mkdir()
    first = archive(source, output)
    (source / "_remote.repositories").write_text(
        "# changed timestamp\ndemo.jar>central=\n"
    )
    assert archive(source, output) == first
    unpack(output, first, tmp_path / "restored")
    assert (tmp_path / "restored/demo.jar").read_bytes() == b"demo"
    original = tree_digest(source)
    (source / "demo.jar").write_bytes(b"changed")
    assert tree_digest(source) != original
    (output / first[7:]).write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="digest mismatch"):
        unpack(output, first, tmp_path / "bad")
