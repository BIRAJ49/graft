"""Run the complete local synthetic acceptance using explicitly enrolled fixture inputs."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from services.api.app import create_app
from services.api.config import Config, postgres_url
from services.api.fixtures import ORDERS_WORKLOAD
from services.worker.approval import approve
from services.worker.corpus import inventory
from services.worker.fixtures import SEED_PATHS
from services.worker.pins import enroll
from services.worker.preview import process, snapshot
from services.worker.replay import read_object, replay
from services.worker.staging import replay_staging


def login(client, identity):
    response = client.post("/dev/session", json={"fixture": identity})
    response.raise_for_status()
    return response.json()["csrf_token"]


def send(client, path, payload, csrf):
    response = client.post(
        path,
        json=payload,
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": str(uuid4())},
    )
    response.raise_for_status()
    return response.json()


def prepare_draft(client, result, output):
    csrf = login(client, "admin")
    package = read_object(output, result["package_policy"])
    profile = read_object(output, result["profile"])
    send(
        client,
        "/v1/package-policies",
        dict(digest=result["package_policy"], manifest=package),
        csrf,
    )
    for rid in (101, 102, 103, 104, 105):
        send(
            client,
            f"/v1/repositories/{rid}/build-profiles",
            dict(digest=result["profile"], manifest=profile, make_default=True),
            csrf,
        )
    csrf = login(client, "owner")
    settings = client.get("/v1/settings").json()
    repos = {r["repo_id"]: r for r in client.get("/v1/repositories").json()["items"]}
    scope = []
    for rid in (102, 103, 104, 105):
        item = dict(
            repo_id=rid,
            branch="main",
            build_profile=repos[rid]["default_build_profile"],
            required_checks=[],
            workload_ids=[],
            expected_workloads=[],
        )
        if rid == 102:
            item["workload_ids"] = [str(ORDERS_WORKLOAD)]
            item["expected_workloads"] = [
                dict(
                    inventory_key="orders-primary",
                    environment="production",
                    workload_id=str(ORDERS_WORKLOAD),
                ),
                dict(inventory_key="orders-secondary", environment="production"),
            ]
        scope.append(item)
    payload = dict(
        seed_repo_id=101,
        seed_pr_number=7,
        selected_paths=list(SEED_PATHS),
        library_coordinate="example:client",
        target_version="4.2.1",
        policy_digest=settings["policy_digest"],
        engine_selection=dict(
            engine_kind="rule_baseline", engine_bundle=result["engine_bundle"]
        ),
        scope=scope,
    )
    return payload, csrf


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--maven", required=True)
    parser.add_argument("--java", required=True)
    parser.add_argument("--enroll", action="store_true")
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    if os.environ.get("GRAFT_ENVIRONMENT") != "development":
        parser.error("Development fixture gate only")
    output = args.output.resolve()
    if args.enroll:
        enroll(output, args.maven, args.java)
    config = Config(
        database_url=os.environ["GRAFT_TEST_DATABASE_URL"],
        session_secret="week-two-local-gate-session-only",
        environment="development",
        identity_mode="development",
    )
    engine = create_engine(postgres_url(os.environ["GRAFT_WORKER_DATABASE_URL"]))
    try:
        with TestClient(create_app(config)) as client:
            login(client, "owner")
            settings = client.get("/v1/settings").json()
            policy = {
                k: v
                for k, v in settings.items()
                if k not in ("revision", "policy_digest")
            }
            first = replay(output, args.maven, args.java, tenant_policy=policy)
            second = replay(output, args.maven, args.java, tenant_policy=policy)
            if first != second:
                raise RuntimeError("Pinned replay differs")
            if [t["decision"] for t in first["targets"]] != [
                "applicable",
                "needs_review",
                "already_fixed",
                "needs_review",
            ]:
                raise RuntimeError("Synthetic acceptance failed")
            staging = replay_staging(output, first)
            (output / "staging-fixture.json").write_text(json.dumps(staging, indent=2))
            (output / "corpus-inventory.json").write_text(
                json.dumps(inventory(output, first), indent=2)
            )
            approve(first, output, os.environ["GRAFT_APPROVER_DATABASE_URL"])
            payload, csrf = prepare_draft(client, first, output)
            campaign = send(client, "/v1/campaigns", payload, csrf)
            cid = UUID(campaign["id"])
            snap = snapshot(engine, cid)
            if not snap or snapshot(engine, cid) is not None:
                raise RuntimeError("Lease exclusivity failed")
            if not process(engine, snap, output, args.maven, args.java):
                raise RuntimeError("Preview not published")
            path = "/v1/campaigns/" + str(cid)
            ready = client.get(path).json()
            targets = client.get(path + "/targets").json()["items"]
            if not ready["preview_ready"] or [t["decision"] for t in targets] != [
                "applicable",
                "needs_review",
                "already_fixed",
                "needs_review",
            ]:
                raise RuntimeError("Unexpected API preview")
            preview = dict(
                campaign=ready,
                targets=targets,
                criteria=client.get(path + "/preview/fix-criteria").json(),
                identical_replays=True,
            )
            (output / "demo.json").write_text(json.dumps(preview, indent=2))
            (output / "result.json").write_text(json.dumps(first, indent=2))
            print(
                json.dumps(
                    dict(
                        campaign_id=str(cid),
                        preview_digest=ready["preview_digest"],
                        decisions=[t["decision"] for t in targets],
                        identical_replays=True,
                    ),
                    indent=2,
                ),
                flush=True,
            )
        if args.test:
            env = {
                **os.environ,
                "GRAFT_REPLAY_RESULT": str(output / "result.json"),
                "GRAFT_EVIDENCE_DIRECTORY": str(output),
            }
            subprocess.run([sys.executable, "-m", "pytest", "-q"], env=env, check=True)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
