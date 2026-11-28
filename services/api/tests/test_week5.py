"""Local workflow acceptance; never contacts real GitHub or a live runner."""
import json
import os
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4, UUID

import pytest
import rfc8785
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from cryptography.hazmat.primitives.asymmetric import rsa, ed25519

from adapters import oidc
from domain.commands import Problem
from services.api import workflow as campaign_workflow
from services.api.app import create_app
from services.api.config import postgres_url
from services.api.database import execute
from services.api.fixtures import PRIMARY_TENANT, OTHER_TENANT
from services.api.tests.helpers import _expect, _login, _draft
from services.worker import workflow
from services.worker.protocol import admission, execute_fixture
from services.worker.replay import read_object, store
from domain.artifacts import store_blob
from domain.commands import digest


def test_production_runner_denied():
    for environment,backend in [("production","fixture-native"),("production","vm"),("development","unknown")]:
        with pytest.raises(ValueError):
            admission(environment,backend)


def test_attempt_read_rechecks_repository_availability(monkeypatch):
    monkeypatch.setattr(campaign_workflow.campaigns, "visible_summary", lambda *_: None)
    monkeypatch.setattr(
        campaign_workflow.campaigns, "_campaign", lambda *_: {"seed_repo_id": 101}
    )
    principal = SimpleNamespace(has_access=lambda _: True)
    for disabled in (101, 102):
        monkeypatch.setattr(
            campaign_workflow, "repository", lambda _, repo_id: {"available": repo_id != disabled}
        )
        with pytest.raises(Problem) as error:
            campaign_workflow.authorize_read(object(), principal, uuid4(), 102)
        assert error.value.status == 404


def test_missing_manifest_does_not_block_next_attempt(monkeypatch, tmp_path):
    tenant, campaign = uuid4(), uuid4()
    old_job, next_job = uuid4(), uuid4()
    attempts = {
        repo: {
            "campaign_id": campaign, "repo_id": repo, "attempt_no": 1,
            "state": "planned", "is_current": True, "input_manifest": str(repo),
        }
        for repo in (8, 9)
    }
    jobs = [
        {
            "job_id": job_id, "tries": 0, "deadline_at": datetime.now(UTC) + timedelta(minutes=2),
            "payload": {"repo_id": repo, "attempt": 1, "input_digest": str(repo)},
        }
        for job_id, repo in ((old_job, 8), (next_job, 9))
    ]
    updates = []

    @contextmanager
    def transaction(*_):
        yield object()

    def execute(conn, query, **params):
        if "SELECT (policy" in query:
            return SimpleNamespace(scalar_one=lambda: 4)
        if "SELECT count" in query:
            return SimpleNamespace(scalar_one=lambda: 0)
        if "SELECT c.campaign_id" in query:
            return SimpleNamespace(scalar_one_or_none=lambda: campaign)
        if "SELECT * FROM work_item" in query:
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: jobs.pop(0)))
        if "SELECT * FROM attempt" in query:
            return SimpleNamespace(mappings=lambda: SimpleNamespace(one_or_none=lambda: attempts[params["repo"]]))
        if query.startswith("UPDATE"):
            updates.append((query.split()[1], params))

    def read(_, key):
        if key == "8":
            raise FileNotFoundError
        return {"tenant_id": str(tenant), "campaign_id": str(campaign), "repo_id": 9, "attempt": 1}

    monkeypatch.setattr(workflow, "tx", transaction)
    monkeypatch.setattr(workflow, "execute", execute)
    monkeypatch.setattr(workflow, "read_object", read)
    monkeypatch.setattr(workflow, "permitted", lambda *_: True)
    job, inputs = workflow.claim(object(), tenant, tmp_path)
    assert job["job_id"] == next_job and inputs["repo_id"] == 9
    assert updates[0] == ("work_item", {"id": old_job, "reason": "input_manifest_invalid"})
    assert updates[1][0] == "attempt" and updates[1][1]["repo"] == 8


def test_cancel_unresolved(client):
    headers=_login(client)
    campaign=_expect(client.post("/v1/campaigns",json=_draft(client),headers=headers),201)
    path=f"/v1/campaigns/{campaign['id']}/actions"
    headers["Idempotency-Key"]=str(uuid4())
    body={"action":"cancel","reason":"Cancel unprocessed local draft","expected_revision":campaign["revision"]}
    assert _expect(client.post(path,json=body,headers=headers),200,"Campaign")["state"]=="canceled"
    assert _expect(client.post(path,json=body,headers=headers),200)["state"]=="canceled"


@pytest.fixture
def evidence():
    path=os.environ.get("GRAFT_EVIDENCE_DIRECTORY")
    if not path:pytest.skip("Requires local replay evidence")
    root=Path(path)
    return root,json.loads((root/"result.json").read_text())


def test_workflow_lifecycle(config,evidence):
    root,result=evidence
    worker=os.environ.get("GRAFT_WORKER_DATABASE_URL")
    if not worker:pytest.skip("Requires limited worker login")
    # Generate a new provider-pinned draft by using the verified fixture replay, not by fabricating results.
    from services.worker.gate import prepare_draft
    from services.worker.preview import snapshot,publish,pin_recorded_sources
    cfg=config.model_copy(update={"preview_evidence_directory":root})
    e=create_engine(postgres_url(worker))
    try:
        with TestClient(create_app(cfg)) as c:
            body,csrf=prepare_draft(c,result,root)
            headers={"X-CSRF-Token":csrf,"Idempotency-Key":str(uuid4())}
            draft=_expect(c.post("/v1/campaigns",json=body,headers=headers),201)
            cid=UUID(draft["id"]);path=f"/v1/campaigns/{cid}"
            snap=snapshot(e,cid)
            assert snap
            # The source broker supplies the exact recorded archives.
            snap[0]["source_pins"]=pin_recorded_sources(e,snap,root)
            assert publish(e,snap,result,root)
            current=_expect(c.get(path),200)
            action={"action":"activate","reason":"Local fixture activation","expected_revision":current["revision"],"preview_digest":"sha256:"+"0"*64}
            def change(action,expected=200,key=None):
                return _expect(c.post(path+"/actions",json=action,headers={**headers,"Idempotency-Key":key or str(uuid4())}),expected)
            change(action,409)
            action["preview_digest"]=current["preview_digest"]
            key=str(uuid4());active=change(action,key=key)
            assert active["state"]=="active"
            assert change(action,key=key)==active
            for repo in (102,103,105):
                page=_expect(c.get(path+f"/targets/{repo}/attempts"),200,"AttemptPage")
                assert len(page["items"])==1 and page["items"][0]["state"]=="planned"
            assert not _expect(c.get(path+"/targets/104/attempts"),200)["items"]
            job,inputs=workflow.claim(e,PRIMARY_TENANT,root,cid)
            out=execute_fixture(root,job,inputs,result)
            paused=change({"action":"pause","reason":"Pause test","expected_revision":active["revision"]})
            assert workflow.claim(e,PRIMARY_TENANT,root,cid) is None
            assert not workflow.finish(e,PRIMARY_TENANT,root,job,inputs,out)
            active=change({"action":"resume","reason":"Resume test","expected_revision":paused["revision"]})
            job,inputs=workflow.claim(e,PRIMARY_TENANT,root,cid)
            out=execute_fixture(root,job,inputs,result)
            with workflow.tx(e,PRIMARY_TENANT) as conn:
                execute(conn,"UPDATE work_item SET lease_until=now()-interval '1 second' WHERE job_id=:id",id=job["job_id"])
            assert not workflow.finish(e,PRIMARY_TENANT,root,job,inputs,out)
            recovered,inputs=workflow.claim(e,PRIMARY_TENANT,root,cid)
            assert recovered["lease_token"]!=job["lease_token"]
            assert not workflow.renew(e,PRIMARY_TENANT,job,inputs)
            out=execute_fixture(root,recovered,inputs,result)
            assert workflow.finish(e,PRIMARY_TENANT,root,recovered,inputs,out)
            while (lease:=workflow.claim(e,PRIMARY_TENANT,root,cid)):
                j,i=lease;assert workflow.finish(e,PRIMARY_TENANT,root,j,i,execute_fixture(root,j,i,result))
            attempt=_expect(c.get(path+"/targets/102/attempts/1"),200,"Attempt")
            assert attempt["state"]=="ready" and attempt["scope_complete"]
            for repo,reason in [(103,"ambiguous_binding"),(105,"unresolved_dependency")]:
                a=_expect(c.get(path+f"/targets/{repo}/attempts/1"),200,"Attempt")
                assert a["state"]=="needs_review" and a["reason"]==reason
            with workflow.tx(e,PRIMARY_TENANT) as conn:
                key=execute(conn,"SELECT manifest_digest FROM fixture_assessment WHERE campaign_id=:id",id=cid).scalar_one()
                assert read_object(root,key)["result"]=="present"
            artifact_path=path+"/targets/102/attempts/1/artifacts/validation"
            link=_expect(c.get(artifact_path),200,"ArtifactLink")
            assert c.get(link["download_url"]).status_code==200
            _login(c,"viewer");_expect(c.get(artifact_path),404)
            _login(c,"other-owner");_expect(c.get(artifact_path),404);_expect(c.get(link["download_url"]),404)
            headers=_login(c)
            retry_path=path+"/targets/103/attempts/1/retry"
            retry={"reason":"Review retry"}
            key=str(uuid4());h={**headers,"Idempotency-Key":key}
            receipt=_expect(c.post(retry_path,json=retry,headers=h),202,"OutcomeReceipt")
            assert _expect(c.post(retry_path,json=retry,headers=h),202)==receipt
            assert [a["attempt"] for a in _expect(c.get(path+"/targets/103/attempts"),200)["items"]]==[2,1]
            canceled=change({"action":"cancel","reason":"End acceptance campaign","expected_revision":active["revision"]})
            assert canceled["state"]=="canceled" and workflow.claim(e,PRIMARY_TENANT,root,cid) is None
    finally:e.dispose()


def test_release_operator(config,evidence):
    root,_=evidence
    url=os.environ.get("GRAFT_APPROVER_DATABASE_URL")
    if not url:pytest.skip("Requires separate approver login")
    auth=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    signer=ed25519.Ed25519PrivateKey.generate()
    cfg=config.model_copy(update={"preview_evidence_directory":root,"release_operator_database_url":type(config.database_url)(url),
        "release_operator_issuer":"https://release.fixture.invalid","release_operator_audience":"graft-release",
        "release_operator_jwks":oidc.jwks(auth),"release_operator_bindings":{"release-fixture":PRIMARY_TENANT},
        "release_signing_keys":{"fixture":signer.public_key().public_bytes_raw().hex()}})
    manifest={"version":1,"purpose":"evaluator","engine_artifact_digest":store_blob(root,b"fixture engine"),
        "feature_schema_digest":store_blob(root,b"fixture schema"),"tool_digest":store_blob(root,uuid4().bytes),
        "evaluation_scorecard_digest":store(root,{"environment":"synthetic-local","families":{"replace_method":{"passed":True,"unsafe":0}}}),
        "operation_families":["replace_method"]}
    key=digest(manifest)
    ref=store(root,{"key_id":"fixture","manifest":key,"signature":signer.sign(rfc8785.dumps(manifest)).hex()})
    body={"bundle_digest":key,"manifest":manifest,"signature_ref":ref,"reason":"Local scorecard test"}
    def bearer(tenant):
        now=int(time.time())
        return "Bearer "+oidc.sign({"iss":cfg.release_operator_issuer,"aud":cfg.release_operator_audience,"sub":"release-fixture",
            "tenant_id":str(tenant),"iat":now,"exp":now+120},auth)
    with TestClient(create_app(cfg)) as c:
        h=_login(c,"admin")
        _expect(c.post("/v1/engine-bundles",json=body,headers=h),401)
        h={"Authorization":bearer(OTHER_TENANT),"Idempotency-Key":str(uuid4())}
        _expect(c.post("/v1/engine-bundles",json=body,headers=h),401)
        h={"Authorization":bearer(PRIMARY_TENANT),"Idempotency-Key":str(uuid4())}
        _expect(c.post("/v1/engine-bundles",json={**body,"signature_ref":store(root,{"key_id":"unknown","manifest":key,"signature":"00"})},headers=h),422)
        h["Idempotency-Key"]=str(uuid4())
        approved=_expect(c.post("/v1/engine-bundles",json=body,headers=h),201,"BundleApproval")
        assert _expect(c.post("/v1/engine-bundles",json=body,headers=h),201)==approved
        assert any(x["bundle_digest"]==key for x in _expect(c.get("/v1/engine-bundles"),200,"BundleApprovalPage")["items"])
        h["Idempotency-Key"]=str(uuid4())
        withdrawn=_expect(c.post("/v1/engine-bundles/evaluator/"+key+"/withdrawal",json={"reason":"Fixture withdrawal"},headers=h),200,"BundleApproval")
        assert withdrawn["withdrawn_at"]


def test_private_package_routing():
    from services.worker.package_routing import resolve_route
    policy={"version":1,"mirrors":[{"mirror_id":"central","endpoint":"https://repo.maven.apache.org/maven2","access":"public"},
        {"mirror_id":"private","endpoint":"https://packages.fixture.invalid/maven","access":"private","credential_ref":"fixture-ref"}],
        "routes":[{"group_prefix":"com","mirror_id":"central","required_access":"public"},
        {"group_prefix":"com.acme","mirror_id":"private","required_access":"private"}],
        "default_public_mirror":"central","artifact_integrity":"require_pinned_digest"}
    assert resolve_route(policy,"com.acme.lib",private_required=True)["mirror_id"]=="private"
    assert resolve_route(policy,"com.acmeish")["mirror_id"]=="central"
    with pytest.raises(ValueError):resolve_route(policy,"com.acmeish",private_required=True)
    policy["routes"][1]["mirror_id"]="central"
    with pytest.raises(ValueError):resolve_route(policy,"com.acme.lib",private_required=True)
