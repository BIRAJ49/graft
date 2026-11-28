"""Create and read a draft using the running loopback development API."""

import argparse
from http.cookiejar import CookieJar
import json
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import uuid4

from services.api.fixtures import ORDERS_WORKLOAD
from services.worker.fixtures import SEED_PATHS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    client = build_opener(HTTPCookieProcessor(CookieJar()))

    def send(path, payload=None, headers=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(
            args.url.rstrip("/") + path,
            data=data,
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        with client.open(request, timeout=15) as response:
            return json.load(response)

    session = send("/dev/session", {"fixture": "owner"})
    settings = send("/v1/settings")
    repos = {repo["repo_id"]: repo for repo in send("/v1/repositories")["items"]}
    profile = repos[102]["default_build_profile"]
    draft = send(
        "/v1/campaigns",
        {
            "seed_repo_id": 101,
            "seed_pr_number": 7,
            "selected_paths": list(SEED_PATHS),
            "library_coordinate": "example:client",
            "target_version": "4.2.1",
            "policy_digest": settings["policy_digest"],
            "scope": [{
                "repo_id": 102,
                "branch": "main",
                "build_profile": profile,
                "required_checks": [],
                "workload_ids": [str(ORDERS_WORKLOAD)],
                "expected_workloads": [
                    {"inventory_key": "orders-primary", "environment": "production", "workload_id": str(ORDERS_WORKLOAD)},
                    {"inventory_key": "orders-secondary", "environment": "production"},
                ],
            }] + [{"repo_id": rid, "branch": "main", "build_profile": repos[rid]["default_build_profile"],
                   "required_checks": [], "workload_ids": [], "expected_workloads": []}
                  for rid in (103, 104, 105)],
        },
        {"X-CSRF-Token": session["csrf_token"], "Idempotency-Key": str(uuid4())},
    )
    path = f"/v1/campaigns/{draft['id']}"
    print(json.dumps({
        "campaign": send(path),
        "targets": send(path + "/targets")["items"],
    }, indent=2))


if __name__ == "__main__":
    main()
