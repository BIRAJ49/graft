"""Exercise the local preview from provider-pinned, authorized source inputs."""
import argparse
import json
import os
from pathlib import Path
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from services.api.app import create_app
from services.api.config import Config, postgres_url
from services.worker.approval import approve
from services.worker.gate import prepare_draft, send
from services.worker.preview import process, snapshot
from services.worker.replay import read_object


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--maven", required=True)
    p.add_argument("--java", required=True)
    args = p.parse_args()
    if os.environ.get("GRAFT_ENVIRONMENT") != "development":
        p.error("Development fixture only")
    out = args.output.resolve()
    result = json.loads((out / "result.json").read_text())
    approve(result, out, os.environ["GRAFT_APPROVER_DATABASE_URL"])
    config = Config(database_url=os.environ["GRAFT_TEST_DATABASE_URL"],
                    session_secret="week4-local-provider-gate-session-only",
                    environment="development", identity_mode="development")
    e = create_engine(postgres_url(os.environ["GRAFT_WORKER_DATABASE_URL"]))
    try:
        with TestClient(create_app(config)) as c:
            payload, csrf = prepare_draft(c, result, out)
            campaign = send(c, "/v1/campaigns", payload, csrf)
            cid = UUID(campaign["id"])
            snap = snapshot(e, cid)
            if not snap or not process(e, snap, out, args.maven, args.java):
                raise RuntimeError("Provider-pinned preview did not publish")
            path = "/v1/campaigns/" + str(cid)
            ready = c.get(path).json()
            targets = c.get(path + "/targets").json()["items"]
            proof = read_object(out, ready["preview_digest"])
            assert len(proof["provider_sources"]) == 5
            assert [t["decision"] for t in targets] == ["applicable", "needs_review", "already_fixed", "needs_review"]
            (out / "demo.json").write_text(json.dumps({"campaign": ready, "targets": targets,
                "criteria": c.get(path + "/preview/fix-criteria").json()}, indent=2))
            print(json.dumps({"campaign_id": str(cid), "preview_digest": ready["preview_digest"],
                              "provider_sources": proof["provider_sources"],
                              "decisions": [t["decision"] for t in targets]}, indent=2))
    finally:
        e.dispose()


if __name__ == "__main__":
    main()
