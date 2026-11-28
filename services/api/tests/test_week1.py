"""Week 1 HTTP acceptance against the migrated PostgreSQL runtime role."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from services.api.app import create_app
from services.api.database import execute, json_value
from services.api.fixtures import FIXTURE_ISSUER
from services.api.session import COOKIE_NAME
from services.api.tests.helpers import _draft, _expect, _login


def test_create_edit_and_read_after_restart(client, config):
    _expect(client.get("/v1/session"), 401, "Error")
    headers = _login(client)
    _expect(client.get("/v1/session"), 200, "Session")
    payload = _draft(client)
    campaign = _expect(
        client.post("/v1/campaigns", json=payload, headers=headers), 201, "Campaign"
    )
    assert campaign["state"] == "draft" and not campaign["preview_ready"]
    assert "seed_before" not in campaign
    path = f"/v1/campaigns/{campaign['id']}"
    targets = _expect(client.get(path + "/targets"), 200, "TargetPage")["items"]
    assert targets[0]["workloads"][0]["status"] == "unknown"
    assert (
        targets[0]["mapping_gap"]
        and targets[0]["unmapped_workloads"][0]["inventory_key"] == "orders-secondary"
    )

    activation = {
        "action": "activate",
        "expected_revision": 1,
        "preview_digest": "sha256:" + "1" * 64,
        "reason": "Demo",
    }
    error = _expect(
        client.post(path + "/actions", json=activation, headers={**headers, "Idempotency-Key": str(uuid4())}), 409, "Error"
    )
    assert error["code"] == "preview_unresolved"

    claims = client.app.state.tokens.authenticate(client.cookies.get(COOKIE_NAME))
    with client.app.state.db.transaction(claims, write=True) as (conn, _principal):
        execute(
            conn,
            """
            UPDATE campaign SET seed_before=:before,seed_after=:after,preview_digest=:digest,
                preview_manifest_ref='fixture-preview',preview_evaluator_bundle=(
                    SELECT bundle_digest FROM bundle_approval WHERE purpose='evaluator' AND manifest_ref='fixture:signed-bundles/evaluator/manifest'
                ), preview_summary=CAST(:summary AS jsonb),
                fix_criteria='{}',fix_criteria_digest=:digest
            WHERE campaign_id=:id
            """,
            before="a" * 40,
            after="b" * 40,
            digest="sha256:" + "c" * 64,
            id=campaign["id"],
            summary=json_value(
                {
                    "repositories": 2,
                    "workloads": 1,
                    "unmapped_repositories": 1,
                    "estimated_sandbox_minutes": 3,
                }
            ),
        )
    assert _expect(client.get(path), 200, "CampaignRead")["preview_ready"]

    edit_headers = {**headers, "Idempotency-Key": str(uuid4())}
    edited = {
        **payload,
        "expected_revision": 1,
        "target_version": "4.2.2",
        "scope": payload["scope"][:1],
    }
    saved = _expect(
        client.patch(path, json=edited, headers=edit_headers), 200, "Campaign"
    )
    assert (
        saved["revision"] == 2
        and saved["target_version"] == "4.2.2"
        and not saved["preview_ready"]
    )
    assert {
        "seed_before",
        "seed_after",
        "preview_digest",
        "fix_criteria_digest",
    }.isdisjoint(saved)
    assert (
        _expect(client.patch(path, json=edited, headers=edit_headers), 200, "Campaign")
        == saved
    )
    error = _expect(
        client.patch(
            path, json=edited, headers={**edit_headers, "Idempotency-Key": str(uuid4())}
        ),
        409,
        "Error",
    )
    assert error["code"] == "stale_revision"

    with TestClient(create_app(config)) as restarted:
        restarted.cookies.set(COOKIE_NAME, client.cookies.get(COOKIE_NAME))
        assert _expect(restarted.get(path), 200, "CampaignRead") == saved
        page = _expect(
            restarted.get(
                path + "/targets",
                params={"status": "unknown", "environment": "production"},
            ),
            200,
            "TargetPage",
        )
        assert [item["repo_id"] for item in page["items"]] == [102]

    with client.app.state.db.transaction(claims, write=True) as (conn, _principal):
        rows = (
            execute(
                conn,
                "SELECT payload->>'revision' FROM work_item WHERE payload->>'campaign_id'=:id ORDER BY operation_key",
                id=campaign["id"],
            )
            .scalars()
            .all()
        )
        assert rows == ["1", "2"]
        assert execute(conn, "SELECT current_user").scalar_one() == "graft_command"


def test_atomic_replay_conflicts_and_validation(client):
    headers = _login(client)
    payload = _draft(client)

    def create():
        return _expect(
            client.post("/v1/campaigns", json=payload, headers=headers), 201, "Campaign"
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: create(), range(2)))
    assert replies[0] == replies[1]

    error = _expect(
        client.post(
            "/v1/campaigns", json={**payload, "seed_pr_number": 8}, headers=headers
        ),
        409,
        "Error",
    )
    assert error["code"] == "idempotency_conflict"
    invalid = {**payload, "seed_pr_number": 9007199254740992}
    error = _expect(
        client.post("/v1/campaigns", json=invalid, headers=headers), 422, "Error"
    )
    assert error["field"] == "seed_pr_number"
    error = _expect(
        client.post(
            "/v1/campaigns", json=payload, headers={"Idempotency-Key": "only-key"}
        ),
        403,
        "Error",
    )
    assert error["code"] == "csrf_failed"
    malformed = client.post(
        "/v1/campaigns",
        content='{"seed_repo_id":101,"seed_repo_id":102}',
        headers={**headers, "Content-Type": "application/json"},
    )
    _expect(malformed, 400, "Error")

    claims = client.app.state.tokens.authenticate(client.cookies.get(COOKIE_NAME))
    with client.app.state.db.transaction(claims, write=True) as (conn, _principal):
        count = execute(
            conn,
            "SELECT count(*) FROM work_item WHERE payload->>'campaign_id'=:id",
            id=replies[0]["id"],
        ).scalar_one()
        assert count == 1


def test_repository_and_tenant_boundaries(client):
    headers = _login(client)
    payload = _draft(client)
    campaign = _expect(
        client.post("/v1/campaigns", json=payload, headers=headers), 201, "Campaign"
    )
    path = f"/v1/campaigns/{campaign['id']}"
    page = _expect(
        client.get(path + "/targets", params={"limit": 1}), 200, "TargetPage"
    )
    assert [item["repo_id"] for item in page["items"]] == [102]
    next_page = _expect(
        client.get(
            path + "/targets", params={"limit": 1, "cursor": page["next_cursor"]}
        ),
        200,
        "TargetPage",
    )
    assert [item["repo_id"] for item in next_page["items"]] == [103]
    _expect(
        client.get(
            path + "/targets", params={"status": "fixed", "cursor": page["next_cursor"]}
        ),
        400,
        "Error",
    )

    _login(client, "maintainer")
    _expect(
        client.get(path + "/targets", params={"cursor": page["next_cursor"]}),
        400,
        "Error",
    )
    detail = _expect(client.get(path), 200, "CampaignRead")
    assert detail["view"] == "summary"
    assert detail["preview_summary"] == {
        "repositories": 1,
        "workloads": 1,
        "unmapped_repositories": 0,
        "unmapped_workloads": 1,
    }
    assert {"seed_repo_id", "seed_pr_number", "selected_paths"}.isdisjoint(detail)
    targets = _expect(client.get(path + "/targets"), 200, "TargetPage")
    assert [item["repo_id"] for item in targets["items"]] == [102]
    repos = _expect(client.get("/v1/repositories"), 200, "RepositoryPage")
    assert [item["repo_id"] for item in repos["items"]] == [102]
    summaries = _expect(
        client.get("/v1/campaigns", params={"limit": 1}), 200, "CampaignPage"
    )
    assert summaries["items"][0]["view"] == "summary"

    _login(client, "other-owner")
    _expect(client.get(path), 404, "Error")
    _expect(client.get(path + "/targets"), 404, "Error")
    assert _expect(client.get("/v1/campaigns"), 200, "CampaignPage")["items"] == []
    assert [
        item["repo_id"]
        for item in _expect(client.get("/v1/repositories"), 200, "RepositoryPage")[
            "items"
        ]
    ] == [201]


def test_settings_and_grants_reauthorize_after_revocation(client):
    owner_headers = _login(client)
    payload = _draft(client)
    _expect(
        client.post("/v1/campaigns", json=payload, headers=owner_headers),
        201,
        "Campaign",
    )
    owner_cookie = client.cookies.get(COOKIE_NAME)
    # Independent browser session for admin; switching identity revokes old sessions.
    client.cookies.clear()
    admin_headers = _login(client, "admin")
    settings = _expect(client.get("/v1/settings"), 200, "Settings")
    changed = {
        "expected_revision": settings["revision"],
        "max_concurrent_builds": settings["max_concurrent_builds"] + 1,
        "reason": "Change demo capacity",
    }
    updated = _expect(
        client.patch("/v1/settings", json=changed, headers=admin_headers),
        200,
        "Settings",
    )
    assert updated["policy_digest"] != settings["policy_digest"]
    assert updated["source_retention_days"] == settings["source_retention_days"]
    assert (
        _expect(
            client.patch("/v1/settings", json=changed, headers=admin_headers),
            200,
            "Settings",
        )
        == updated
    )

    _expect(client.get("/v1/repositories/101/grants"), 200, "RepoGrantPage")
    grant_headers = {**admin_headers, "Idempotency-Key": str(uuid4())}
    grant = {
        "issuer": FIXTURE_ISSUER,
        "subject": "campaign-owner",
        "level": "revoke",
        "reason": "Check replay authorization",
    }
    try:
        assert _expect(
            client.put(
                "/v1/repositories/101/grants", json=grant, headers=grant_headers
            ),
            200,
            "GrantResult",
        )["updated"]
        with TestClient(create_app(client.app.state.config)) as owner:
            owner.cookies.set(COOKIE_NAME, owner_cookie)
            _expect(
                owner.post("/v1/campaigns", json=payload, headers=owner_headers),
                404,
                "Error",
            )
    finally:
        restore_headers = {**admin_headers, "Idempotency-Key": str(uuid4())}
        _expect(
            client.put(
                "/v1/repositories/101/grants",
                json={**grant, "level": "manage"},
                headers=restore_headers,
            ),
            200,
            "GrantResult",
        )

    stale = _expect(
        client.post("/v1/campaigns", json=payload, headers=_login(client)), 409, "Error"
    )
    assert stale["code"] == "stale_policy"
    restore_headers = _login(client, "admin")
    _expect(
        client.patch(
            "/v1/settings",
            json={
                "expected_revision": updated["revision"],
                "max_concurrent_builds": settings["max_concurrent_builds"],
                "reason": "Restore test capacity",
            },
            headers=restore_headers,
        ),
        200,
        "Settings",
    )


def test_disabled_identity_mode_rejects_fixture_session(client):
    _login(client)
    cookie = client.cookies.get(COOKIE_NAME)
    disabled = client.app.state.config.model_copy(
        update={"identity_mode": "disabled", "environment": "production"}
    )
    with TestClient(create_app(disabled)) as service:
        service.cookies.set(COOKIE_NAME, cookie)
        _expect(service.post("/dev/session", json={"fixture": "owner"}), 404, "Error")
        _expect(service.get("/v1/session"), 401, "Error")


def test_production_cannot_enable_development_identity(monkeypatch):
    monkeypatch.setenv("GRAFT_ENVIRONMENT", "production")
    monkeypatch.setenv("GRAFT_IDENTITY_MODE", "development")
    monkeypatch.setenv("GRAFT_SESSION_SECRET", "week-one-api-test-session-key-only")
    monkeypatch.setenv("GRAFT_DATABASE_URL", "postgresql://fixture@localhost/graft")
    with pytest.raises(ValidationError, match="Development identity requires"):
        with TestClient(create_app()):
            pass
