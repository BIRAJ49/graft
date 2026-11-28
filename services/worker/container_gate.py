"""Synthetic-only offline runner smoke test, with no database or provider credentials."""
import argparse
import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from domain.artifacts import store_blob
from services.api.config import ROOT
from services.api.fixtures import PRIMARY_TENANT
from services.worker.approval import bundle
from services.worker.fixtures import generate
from services.worker.protocol import execute_fixture
from services.worker.replay import replay, store, read_object


def exercise(output, result):
    _, evaluator = bundle(result, output)
    criteria = store(output, json.loads(
        (ROOT / "docs/contracts/fixtures/manifests.json").read_text()
    )["fix-criteria"]["valid"], "fix-criteria")
    campaign = str(uuid4())
    scope = store(output, {"environment": "synthetic-local", "campaign": campaign})
    outcomes = {}
    with TemporaryDirectory(prefix="graft-container-source-") as temp:
        repos = generate(Path(temp))
        for item in result["targets"]:
            repo = item["repo_id"]
            if item["decision"] == "already_fixed":
                continue
            path, before, _ = repos[repo]
            assert before == item["base_sha"]
            archive = subprocess.run(
                ["git", "-C", str(path), "archive", "--format=tar", before],
                check=True, capture_output=True,
            ).stdout
            source = store_blob(output, archive)
            inputs = dict(tenant_id=str(PRIMARY_TENANT), campaign_id=campaign,
                repo_id=repo, attempt=1, scope_digest=scope, base_sha=before,
                profile=result["profile"], evidence=item["evidence_digest"],
                seed=result["seed"], tool_digest=result["tool"],
                policy_digest=result["policy"], engine_kind="rule_baseline",
                engine_bundle=result["engine_bundle"], evaluator_bundle=evaluator,
                criteria=criteria, source=[{"sha": before, "archive_digest": source}])
            job = dict(job_id=uuid4(), lease_token=uuid4(),
                       deadline_at=datetime.now(UTC) + timedelta(minutes=15))
            value = execute_fixture(output, job, inputs, result)
            outcomes[repo] = value["state"]
            if repo == 102:
                assert value["scope_complete"]
                assert read_object(output, value["assessment"])["result"] == "present"
                assert {m["request"]["stage"] for m in value["messages"]} == {"index", "rank", "verify", "assess"}
            else:
                assert not value["scope_complete"]
    assert outcomes == {102: "ready", 103: "needs_review", 105: "needs_review"}
    return outcomes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--enrolled", type=Path, required=True)
    p.add_argument("--maven", required=True)
    p.add_argument("--java", required=True)
    args = p.parse_args()
    with TemporaryDirectory(prefix="graft-offline-gate-") as tmp:
        output = Path(tmp) / "evidence"
        shutil.copytree(args.enrolled, output)
        result = replay(output, args.maven, args.java)
        print(json.dumps({"environment": "synthetic-local", "outcomes": exercise(output, result)}))


if __name__ == "__main__":
    main()
