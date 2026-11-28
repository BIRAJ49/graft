"""Common HTTP assertions and synthetic draft inputs."""

from uuid import uuid4

from services.api.contracts import validator
from services.api.fixtures import ORDERS_WORKLOAD


def _login(client, identity="owner"):
    response = client.post("/dev/session", json={"fixture": identity})
    body = _expect(response, 200, "Session")
    return {"X-CSRF-Token": body["csrf_token"], "Idempotency-Key": str(uuid4())}


def _expect(response, status, schema=None):
    assert response.status_code == status, response.text
    assert response.headers["X-Request-ID"]
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    if schema:
        validator(schema).validate(body)
    return body


def _draft(client):
    settings = _expect(client.get("/v1/settings"), 200, "Settings")
    repos = _expect(client.get("/v1/repositories"), 200, "RepositoryPage")
    profiles = {
        repo["repo_id"]: repo["default_build_profile"] for repo in repos["items"]
    }
    return {
        "seed_repo_id": 101,
        "seed_pr_number": 7,
        "selected_paths": ["billing/pom.xml"],
        "library_coordinate": "example:client",
        "target_version": "4.2.1",
        "policy_digest": settings["policy_digest"],
        "scope": [
            {
                "repo_id": 102,
                "branch": "main",
                "build_profile": profiles[102],
                "required_checks": [],
                "workload_ids": [str(ORDERS_WORKLOAD)],
                "expected_workloads": [
                    {
                        "inventory_key": "orders-primary",
                        "environment": "production",
                        "workload_id": str(ORDERS_WORKLOAD),
                    },
                    {"inventory_key": "orders-secondary", "environment": "production"},
                ],
            },
            {
                "repo_id": 103,
                "branch": "main",
                "build_profile": profiles[103],
                "required_checks": [],
                "workload_ids": [],
                "expected_workloads": [],
            },
        ],
    }
