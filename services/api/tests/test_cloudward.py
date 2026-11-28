from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from domain.commands import Problem
from services.api import cloudward
from services.api.app import create_app
from services.api.config import CloudWardIdentity, Config
from services.api.session import Principal, Tokens


@pytest.fixture
def integration():
    binding = CloudWardIdentity(
        workspace_id=uuid4(), user_id=uuid4(), tenant_id=uuid4(),
        issuer="https://identity.example", subject="orders-maintainer",
    )
    settings = Config(
        database_url="postgresql://localhost/graft",
        session_secret="synthetic-session-key-for-offline-tests",
        cloudward_read_key="synthetic-read-key-for-offline-tests",
        cloudward_identities=[binding],
    )
    return settings, binding, uuid4()


def assertion(settings, binding, workload_id, ttl=30, purpose=cloudward.PURPOSE):
    token = Tokens(settings.cloudward_read_key.get_secret_value()).issue(
        purpose,
        {
            "workspace_id": str(binding.workspace_id),
            "user_id": str(binding.user_id),
            "workload_id": str(workload_id),
        },
        ttl,
    )
    return f"Bearer {token}"


def test_assertion_scopes_identity_workload_and_expiration(integration):
    settings, binding, workload_id = integration
    token = assertion(settings, binding, workload_id)
    claims = cloudward.authenticate_read(settings, token, workload_id)
    assert (claims.tenant_id, claims.issuer, claims.subject) == (
        binding.tenant_id, binding.issuer, binding.subject
    )
    for invalid, scope in [
        (token, uuid4()),
        (assertion(settings, binding, workload_id, ttl=-1), workload_id),
        (assertion(settings, binding, workload_id, ttl=120), workload_id),
        (assertion(settings, binding, workload_id, purpose="session"), workload_id),
    ]:
        with pytest.raises(Problem) as exc:
            cloudward.authenticate_read(settings, invalid, scope)
        assert exc.value.status == 401
    unknown_user = binding.model_copy(update={"user_id": uuid4()})
    with pytest.raises(Problem) as exc:
        cloudward.authenticate_read(settings, assertion(settings, unknown_user, workload_id), workload_id)
    assert exc.value.status == 404


def test_endpoint_uses_native_repository_grants_and_coverage(integration, monkeypatch):
    settings, binding, workload_id = integration
    app = create_app(settings)
    app.state.config = settings
    grants = {}
    role = "viewer"

    @contextmanager
    def transaction(claims):
        assert claims.tenant_id == binding.tenant_id
        yield object(), Principal(claims, role, grants)

    app.state.db = SimpleNamespace(transaction=transaction)
    campaign_id = uuid4()
    projection_calls = []

    def execute(conn, query, **params):
        assert params["workload_id"] == workload_id
        if "FROM workload" in query:
            row = {"repo_id": 42, "environment": "staging"}
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: row))
        assert "FROM current_workload_evidence" in query and params["repo_id"] == 42
        assert "a.is_current" in query and "seed.enabled AND seed_installation.enabled" in query
        assert "ORDER BY provider_revision DESC" in query and "checked_sha=p.merge_sha" in query
        projection_calls.append(query)
        rows = [{
            "campaign_id": campaign_id,
            "campaign_state": "active",
            "status": "regressed",
            "disposition": "in_scope",
            "regression": True,
            "last_observed_at": datetime.now(UTC),
            "active_artifact_digests": ["sha256:" + "a" * 64],
            "verification": (
                {"attempt": 2, "state": "ready", "scope_complete": True}
                if params["include_verification"] and 43 in params["readable_repositories"]
                else None
            ),
            "publication": (
                {
                    "attempt": 1, "state": "open", "pr_number": 47,
                    "head_sha": "b" * 40, "merge_sha": None,
                    "head_verification": "passed", "merge_group_verification": "unresolved",
                    "merge_verification": None, "observed_at": datetime.now(UTC),
                }
                if params["include_publication"] and (
                    params["can_review_target"] or 43 in params["readable_repositories"]
                )
                else None
            ),
        }]
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: rows))

    monkeypatch.setattr(cloudward, "execute", execute)
    monkeypatch.setattr(cloudward, "repository", lambda *_: {"available": True, "full_name": "team/orders"})
    client = TestClient(app)
    headers = {"Authorization": assertion(settings, binding, workload_id)}
    path = f"/internal/v1/cloudward/workloads/{workload_id}/patch-status"
    assert client.get(path, headers=headers).status_code == 404
    assert projection_calls == []
    grants[42] = "read"
    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["campaigns"][0]["campaign_id"] == str(campaign_id)
    assert response.json()["campaigns"][0]["status"] == "regressed"
    assert "verification" not in response.json()["campaigns"][0]
    assert "publication" not in response.json()["campaigns"][0]
    verification_only = client.get(path + "?include_verification=true", headers=headers).json()["campaigns"][0]
    assert verification_only["verification"] is None
    assert "publication" not in verification_only

    both = path + "?include_verification=true&include_publication=true"
    assert client.get(both, headers=headers).json()["campaigns"][0]["publication"] is None
    role = "maintainer"
    grants[42] = "review"
    target_only = client.get(both, headers=headers).json()["campaigns"][0]
    assert target_only["verification"] is None
    assert target_only["publication"]["pr_number"] == 47
    assert target_only["publication"]["head_verification"] == "passed"
    assert target_only["publication"]["merge_group_verification"] == "unresolved"

    role = "viewer"
    grants[42] = "read"
    grants[43] = "read"
    verified = client.get(both, headers=headers)
    assert verified.status_code == 200, verified.text
    assert verified.json()["campaigns"][0]["verification"] == {
        "attempt": 2, "state": "ready", "scope_complete": True,
    }
    assert verified.json()["campaigns"][0]["publication"]["pr_number"] == 47
