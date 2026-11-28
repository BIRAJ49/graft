"""Recorded-provider end-to-end publication tests using limited DB roles."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from adapters.recorded_publication import RecordedProvider, LostResponse
from domain.artifacts import store_blob
from services.api.app import create_app
from services.api.config import CloudWardIdentity, postgres_url
from services.api.database import execute
from services.api.fixtures import FIXTURE_ISSUER, ORDERS_WORKLOAD, PRIMARY_TENANT
from services.api.tests.test_cloudward import assertion
from services.api.tests.helpers import _expect,_login
from services.worker import publication,workflow
from services.worker.fixtures import generate,git
from services.worker.gate import prepare_draft
from services.worker.preview import snapshot,publish,pin_recorded_sources
from services.worker.protocol import execute_fixture
from services.worker.replay import read_object

@pytest.fixture
def env(config,tmp_path):
    evidence=os.environ.get("GRAFT_EVIDENCE_DIRECTORY")
    worker=os.environ.get("GRAFT_WORKER_DATABASE_URL")
    publisher=os.environ.get("GRAFT_PUBLISHER_DATABASE_URL")
    if not all((evidence,worker,publisher)):pytest.skip("Requires replay evidence and dedicated worker/publisher roles")
    root=tmp_path/"evidence"
    # Immutable content-addressed fixtures; exclude provider state and prior demos.
    root.mkdir()
    for p in Path(evidence).iterdir():
        if p.is_file() and (len(p.name)==64 or p.name in ("result.json","lock.json")):
            os.link(p,root/p.name)
    result=json.loads((root/"result.json").read_text())
    w=create_engine(postgres_url(worker)); pub=create_engine(postgres_url(publisher))
    bindings = [
        CloudWardIdentity(
            workspace_id=uuid4(), user_id=uuid4(), tenant_id=PRIMARY_TENANT, issuer=FIXTURE_ISSUER, subject=subject
        )
        for subject in ("orders-maintainer", "orders-viewer")
    ]
    updates={
        "preview_evidence_directory": root,
        "cloudward_read_key": type(config.session_secret)("synthetic-week6-connector-key-for-tests"),
        "cloudward_identities": bindings,
    }
    ingress=os.environ.get("GRAFT_GITHUB_INGRESS_DATABASE_URL")
    if ingress:
        updates.update(github_mode="recorded",github_ingress_database_url=type(config.database_url)(ingress),
            github_webhook_secret=type(config.database_url)("recorded-fixture-webhook-not-production"))
    cfg=config.model_copy(update=updates)
    try:
        publication.verify_role(pub)
        with TestClient(create_app(cfg)) as c:
            yield c,w,pub,root,result
    finally:w.dispose();pub.dispose()

def activate(env,checks=True,enrolled_workload=False):
    c,w,pub,root,result=env
    body,csrf=prepare_draft(c,result,root)
    body["scope"]=[x for x in body["scope"] if x["repo_id"]==102]
    if enrolled_workload:
        name = f"orders-rollout-{uuid4()}"
        workload = _expect(c.post("/v1/workloads", headers=_login(c, "admin"), json={
            "repo_id": 102, "service": name, "environment": "staging", "reporter_identity": "demo-orders",
            "max_age_seconds": 600, "reporter_issuer": FIXTURE_ISSUER, "build_module": "billing",
            "build_profile_digest": result["profile"],
        }), 201, "Workload")
        body["scope"][0]["workload_ids"] = [workload["id"]]
        body["scope"][0]["expected_workloads"] = [
            {"inventory_key": name, "environment": workload["environment"], "workload_id": workload["id"]},
        ]
        csrf = _login(c)["X-CSRF-Token"]
    if checks:
        body["scope"][0]["required_checks"]=[{"name":"build","provider_app_id":42,"source":"github_app","contexts":["head","merge_group","merge_result"]}]
    h={"X-CSRF-Token":csrf,"Idempotency-Key":str(uuid4())}
    # prepare_draft uses the enrolled fixture, with all target definitions in replay.
    draft=_expect(c.post("/v1/campaigns",json=body,headers=h),201)
    cid=UUID(draft["id"]);path=f"/v1/campaigns/{cid}"
    snap=snapshot(w,cid);assert snap
    snap[0]["source_pins"]=pin_recorded_sources(w,snap,root)
    assert publish(w,snap,result,root)
    current=_expect(c.get(path),200)
    _expect(c.post(path+"/actions",json={"action":"activate","expected_revision":current["revision"],"preview_digest":current["preview_digest"],"reason":"Week 6 fixture"},headers={**h,"Idempotency-Key":str(uuid4())}),200)
    finish_attempt(env,cid)
    return cid,path

def finish_attempt(env,cid):
    c,w,pub,root,result=env
    leased=workflow.claim(w,PRIMARY_TENANT,root,cid)
    assert leased
    job,inputs=leased
    assert workflow.finish(w,PRIMARY_TENANT,root,job,inputs,execute_fixture(root,job,inputs,result))

def changed_commit(root,provider,result,kind):
    item=next(x for x in result["targets"] if x["repo_id"]==102)
    with TemporaryDirectory() as tmp:
        path,base,_=generate(Path(tmp))[102]
        if kind!="base":
            subprocess.run(["git","-C",str(path),"apply","--index","-"],input=(item["diff"]+"\n").encode(),check=True,capture_output=True)
            git(path,"commit","-qm","Deterministic candidate")
        if kind=="bad_merge":
            pom=path/"pom.xml"
            pom.write_text(pom.read_text().replace("4.2.1","4.2.0"))
        else:
            (path/"README.md").write_text("Reviewed fixture "+kind+"\n")
        git(path,"add",".")
        if kind in ("squash_merge","bad_merge"):
            git(path,"reset","--soft",base)
        git(path,"commit","-qm",kind)
        head=git(path,"rev-parse","HEAD")
        return publication.archive_commit(root,provider,path,head)["sha"]

def decision(c,path,attempt,pr=None,verification=None,outcome="accept",status=201):
    body={"attempt":attempt,"outcome":outcome,"reason":"Recorded maintainer review","evidence_ref":"fixture:review"}
    if pr:body.update(pr_id=pr["pr_id"],expected_head_sha=pr["current_head_sha"])
    if verification:body["verification"]={k:verification[k] for k in ("checked_sha","check_context","validation_manifest")}
    h=_login(c,"maintainer")
    response=c.post(path+"/targets/102/decisions",json=body,headers=h)
    value=_expect(response,status,"DecisionReceipt" if status==201 else "Error")
    if status==201:assert _expect(c.post(path+"/targets/102/decisions",json=body,headers=h),201)==value
    return value

def test_publication_recovery_edit_checks_merge(env):
    c,w,pub,root,result=env
    cid,path=activate(env)
    pr_id=publication.reserve(pub,PRIMARY_TENANT,root,cid,102,1)
    assert pr_id
    with pytest.raises(LostResponse):publication.advance(pub,PRIMARY_TENANT,root,cid,102,1,lose_response=True)
    a=_expect(c.get(path+"/targets/102/attempts/1"),200,"Attempt")
    assert a["pull_request"]["state"]=="publishing"
    assert publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)=="open"
    pr=_expect(c.get(path+"/targets/102/attempts/1"),200,"Attempt")["pull_request"]
    provider=RecordedProvider(root,PRIMARY_TENANT,102)
    assert pr["pr_id"]==str(pr_id) and pr["pr_number"]>0
    assert publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)=="open"
    verpath=path+"/targets/102/attempts/1/pr-verifications"
    def hist():return _expect(c.get(verpath),200,"HeadVerificationPage")["items"]
    assert hist()[-1]["result"]=="unresolved"
    assert _expect(c.get(path+"/targets/102/attempts/1"),200,"Attempt")["current_pr_verifications"][0]["result"]=="unresolved"
    provider.check(pr["published_sha"],"head","build",99,"passed") # wrong app
    publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)
    assert hist()[-1]["result"]=="unresolved"
    provider.check(pr["published_sha"],"head","build",42,"passed")
    publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)
    old=hist()[-1];assert old["result"]=="passed"
    decision(c,path,1,pr,old)
    provider.check(pr["published_sha"],"head","build",42,"failed")
    decision(c,path,1,pr,old,status=409)
    publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)
    rerun=_expect(c.get(path+"/targets/102/attempts/1"),200,"Attempt")["current_pr_verifications"]
    assert [check["result"] for check in rerun]==["failed"]
    decision(c,path,1,pr,old,status=409)
    new=changed_commit(root,provider,result,"maintainer_edit")
    provider.edit(pr["publication_branch"],new)
    decision(c,path,1,pr,old,status=409)
    if os.environ.get("GRAFT_GITHUB_INGRESS_DATABASE_URL"):
        import hashlib,hmac
        raw=json.dumps({"installation":{"id":101},"repository":{"id":102},"number":pr["pr_number"],"action":"synchronize"}).encode()
        signature="sha256="+hmac.new(b"recorded-fixture-webhook-not-production",raw,hashlib.sha256).hexdigest()
        headers={"X-GitHub-Delivery":str(uuid4()),"X-GitHub-Event":"pull_request","X-Hub-Signature-256":signature}
        _expect(c.post("/v1/integrations/github/events",content=raw,headers=headers),202)
        _expect(c.post("/v1/integrations/github/events",content=raw,headers=headers),202)
        assert publication.drain_hints(pub,PRIMARY_TENANT,root)==1
    else:publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)
    current=_expect(c.get(path+"/targets/102/attempts/1"),200,"Attempt")
    assert current["pull_request"]["pr_id"]==pr["pr_id"] and current["edit_plan"]==a["edit_plan"]
    pr=current["pull_request"];assert pr["current_head_sha"]==new
    assert hist()[-1]["result"]=="unresolved"
    decision(c,path,1,pr,hist()[-1],status=409)
    provider.check(new,"head","build",42,"passed")
    publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)
    assert hist()[-1]["result"]=="passed"
    group=changed_commit(root,provider,result,"merge_group")
    provider.set_merge_group(pr["publication_branch"],new,group)
    publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)
    group_ver=[x for x in hist() if x["check_context"]=="merge_group"][-1]
    assert group_ver["checked_sha"]==group and group_ver["result"]=="unresolved"
    decision(c,path,1,pr,group_ver,status=409)
    provider.check(group,"merge_group","build",42,"passed")
    publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)
    group_ver=[x for x in hist() if x["check_context"]=="merge_group"][-1]
    decision(c,path,1,pr,group_ver)
    merge=changed_commit(root,provider,result,"squash_merge")
    provider.check(merge,"merge_result","build",42,"passed")
    provider.close(pr["publication_branch"],merge)
    assert publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)=="merged"
    merged=[x for x in hist() if x["check_context"]=="merge_result"][-1]
    assert merged["checked_sha"]==merge and merged["head_sha"]==new and merged["result"]=="passed"
    assert old in hist()
    settings = c.app.state.config
    connector = f"/internal/v1/cloudward/workloads/{ORDERS_WORKLOAD}/patch-status?include_verification=true&include_publication=true"
    for binding in settings.cloudward_identities:
        response = _expect(c.get(connector, headers={
            "Authorization": assertion(settings, binding, ORDERS_WORKLOAD),
        }), 200)
        summary = next(item for item in response["campaigns"] if item["campaign_id"] == str(cid))
        assert summary["verification"] is None
        assert summary["status"] == "unknown"
        if binding.subject == "orders-viewer":
            assert summary["publication"] is None
        else:
            assert summary["publication"]["head_sha"] == new
            assert summary["publication"]["merge_sha"] == merge
            assert summary["publication"]["merge_verification"] == "passed"
    # Exact checked SHA and trusted origin required; final source is separately assessed.
    bad=changed_commit(root,provider,result,"bad_merge")
    provider.check(bad,"merge_result","build",42,"passed")
    with publication.tx(pub,PRIMARY_TENANT) as conn:
        row=publication.attempt_row(conn,cid,102,1)
        intent=read_object(root,publication.reserved(conn,cid,102,1)["manifest_digest"])
        key,outcome=publication.verification(root,provider,row,intent,new,bad,"merge_result")
        assert outcome=="unresolved"
    _login(c,"other-owner");_expect(c.get(verpath),404)

def test_abandon_replace_moving_base_revocation(env):
    c,w,pub,root,result=env
    cid,path=activate(env,False)
    pr=publication.reserve(pub,PRIMARY_TENANT,root,cid,102,1)
    assert pr
    h=_login(c)
    current=_expect(c.get(path),200)
    _expect(c.post(path+"/actions",json={"action":"cancel","expected_revision":current["revision"],"reason":"Cancel intent"},headers=h),200)
    assert publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)=="abandoned"
    provider=RecordedProvider(root,PRIMARY_TENANT,102)
    cid,path=activate(env,False)
    assert publication.reserve(pub,PRIMARY_TENANT,root,cid,102,1)
    provider.set_enabled(False)
    assert publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)=="blocked"
    provider.set_enabled(True)
    assert publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)=="open"
    pr=_expect(c.get(path+"/targets/102/attempts/1"),200)["pull_request"]
    decision(c,path,1,pr,outcome="reject")
    h=_login(c)
    retry=path+"/targets/102/attempts/1/retry"
    _expect(c.post(retry,json={"reason":"Replace rejected draft"},headers=h),409)
    provider.close(pr["publication_branch"])
    assert publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)=="closed"
    h=_login(c)
    _expect(c.post(retry,json={"reason":"Replace closed draft"},headers=h),202)
    finish_attempt(env,cid)
    new=publication.reserve(pub,PRIMARY_TENANT,root,cid,102,2)
    assert str(new)!=pr["pr_id"]
    base=changed_commit(root,provider,result,"base")
    provider.set_base(base)
    assert publication.advance(pub,PRIMARY_TENANT,root,cid,102,2)=="abandoned"
    rows=_expect(c.get(path+"/targets/102/attempts"),200,"AttemptPage")["items"]
    assert rows[0]["attempt"]==3 and rows[0]["base_sha"]==base and rows[0]["state"]=="needs_review"
    assert rows[1]["state"]=="superseded"

def test_live_publication_denied():
    with pytest.raises(ValueError):publication.admission("production","live")


def test_recorded_snapshot_keeps_revision_checks_and_head_together(tmp_path):
    provider = RecordedProvider(tmp_path, PRIMARY_TENANT, 102)
    base, head, group, edited = (value * 40 for value in "abcd")
    archive = store_blob(tmp_path, b"synthetic archive")
    for sha in (head, group, edited):
        provider.register_commit(sha, sha, archive)
    provider.enroll(base)
    intent = {
        "branch": "graft/synthetic", "pr_id": str(uuid4()), "published_sha": head,
        "writer_epoch": 1, "base_sha": base, "tested_tree": head, "body": "Synthetic draft",
    }
    branch = intent["branch"]
    provider.publish(intent)
    provider.set_merge_group(branch, head, group)
    provider.check(head, "head", "build", 42, "passed")
    provider.check(group, "merge_group", "build", 42, "passed")
    _, ref, snapshot = provider.snapshot(branch)
    assert ref["head"] == snapshot["head"] == head
    assert [(context, sha, checks[0]["result"]) for context, sha, checks in snapshot["checks"]] == [
        ("head", head, "passed"), ("merge_group", group, "passed"),
    ]

    provider.check(head, "head", "build", 42, "failed")
    provider.edit(branch, edited)
    provider.edit(branch, head)
    _, ref, refreshed = provider.snapshot(branch)
    assert ref["head"] == refreshed["head"] == head
    assert refreshed["revision"] > snapshot["revision"]
    assert [(context, sha, checks[0]["result"]) for context, sha, checks in refreshed["checks"]] == [
        ("head", head, "failed"),
    ]
    assert snapshot["checks"][0][2][0]["result"] == "passed"
