"""Local Week 6 gate: actual Maven verification, recorded PR retry, edit and merge."""
import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID,uuid4
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from adapters.recorded_publication import RecordedProvider,LostResponse
from services.api.app import create_app
from services.api.config import Config,postgres_url
from services.api.database import execute
from services.api.fixtures import PRIMARY_TENANT
from services.worker import publication,workflow
from services.worker.fixtures import generate,git
from services.worker.gate import prepare_draft,send,login
from services.worker.preview import snapshot,process
from services.worker.replay import read_object

def get(c,path):
    response=c.get(path);response.raise_for_status();return response.json()

def edited(root,provider,item,label):
    with TemporaryDirectory() as tmp:
        path,base,_=generate(Path(tmp))[102]
        subprocess.run(["git","-C",str(path),"apply","--index","-"],input=(item["diff"]+"\n").encode(),check=True,capture_output=True)
        git(path,"commit","-qm","Deterministic candidate")
        (path/"README.md").write_text("Reviewed synthetic fixture: "+label+"\n")
        git(path,"add",".")
        if label=="squash merge result":
            git(path,"reset","--soft",base)
        git(path,"commit","-qm",label)
        if label=="squash merge result" and git(path,"rev-parse","HEAD^")!=base:
            raise RuntimeError("Squash merge parent mismatch")
        return publication.archive_commit(root,provider,path,git(path,"rev-parse","HEAD"))["sha"]

def run(root,maven,java):
    publication.admission(os.environ.get("GRAFT_ENVIRONMENT"),os.environ.get("GRAFT_GITHUB_MODE"))
    result=json.loads((root/"result.json").read_text())
    cfg=Config(database_url=os.environ["GRAFT_TEST_DATABASE_URL"],session_secret="week6-local-gate-fixture-session-only",environment="development",identity_mode="development",preview_evidence_directory=root)
    worker=create_engine(postgres_url(os.environ["GRAFT_WORKER_DATABASE_URL"]))
    pub=create_engine(postgres_url(os.environ["GRAFT_PUBLISHER_DATABASE_URL"]))
    try:
        publication.verify_role(pub)
        with TestClient(create_app(cfg)) as c:
            body,csrf=prepare_draft(c,result,root)
            body["scope"]=[x for x in body["scope"] if x["repo_id"]==102]
            body["scope"][0]["required_checks"]=[{"name":"build","provider_app_id":42,"source":"github_app","contexts":["head","merge_group","merge_result"]}]
            draft=send(c,"/v1/campaigns",body,csrf)
            cid=UUID(draft["id"]);path=f"/v1/campaigns/{cid}"
            snap=snapshot(worker,cid)
            assert snap and process(worker,snap,root,maven,java)
            ready=get(c,path)
            active=send(c,path+"/actions",{"action":"activate","expected_revision":ready["revision"],"preview_digest":ready["preview_digest"],"reason":"Week 6 recorded publication gate"},csrf)
            assert workflow.run(worker,PRIMARY_TENANT,root,maven,java,cid)==1
            pr_id=publication.reserve(pub,PRIMARY_TENANT,root,cid,102,1)
            assert pr_id
            try:publication.advance(pub,PRIMARY_TENANT,root,cid,102,1,lose_response=True)
            except LostResponse:pass
            else:raise RuntimeError("Expected recorded lost response")
            assert publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)=="open"
            attempt_path=path+"/targets/102/attempts/1"
            attempt=get(c,attempt_path);pr=attempt["pull_request"]
            assert pr["pr_id"]==str(pr_id)
            provider=RecordedProvider(root,PRIMARY_TENANT,102)
            provider.check(pr["published_sha"],"head","build",42,"passed")
            publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)
            item=next(x for x in result["targets"] if x["repo_id"]==102)
            head=edited(root,provider,item,"maintainer edit")
            provider.edit(pr["publication_branch"],head)
            publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)
            provider.check(head,"head","build",42,"passed")
            group=edited(root,provider,item,"merge group")
            provider.set_merge_group(pr["publication_branch"],head,group)
            provider.check(group,"merge_group","build",42,"passed")
            publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)
            csrf=login(c,"maintainer")
            history=get(c,attempt_path+"/pr-verifications")["items"]
            v=[x for x in history if x["head_sha"]==head and x["check_context"]=="merge_group"][-1]
            assert v["result"]=="passed"
            decision=send(c,path+"/targets/102/decisions",{"attempt":1,"outcome":"accept","reason":"Recorded maintainer accepts verified head","evidence_ref":"fixture:week6-review","pr_id":str(pr_id),"expected_head_sha":head,"verification":{k:v[k] for k in ("checked_sha","check_context","validation_manifest")}},csrf)
            merge=edited(root,provider,item,"squash merge result")
            provider.check(merge,"merge_result","build",42,"passed")
            provider.close(pr["publication_branch"],merge)
            assert publication.advance(pub,PRIMARY_TENANT,root,cid,102,1)=="merged"
            attempt=get(c,attempt_path)
            history=get(c,attempt_path+"/pr-verifications")["items"]
            v=[x for x in history if x["check_context"]=="merge_result"][-1]
            assert v["checked_sha"]==merge and v["result"]=="passed"
            with publication.tx(pub,PRIMARY_TENANT) as conn:
                row=publication.reserved(conn,cid,102,1)
                receipt=execute(conn,"SELECT manifest_digest FROM fixture_pr_observation WHERE pr_id=:id ORDER BY provider_revision DESC LIMIT 1",id=pr_id).scalar_one()
            proof={"environment":"synthetic-local","production_qualified":False,"campaign":active,"attempt":attempt,"review":decision,
                "head_verifications":history,"publication_intent":row["manifest_digest"],"provider_observation":receipt,
                "merged_source":provider.commit(merge),"merge_verification":v["validation_manifest"]}
            (root/"publication-demo.json").write_text(json.dumps(proof,indent=2))
            print(json.dumps({"campaign_id":str(cid),"pr_id":str(pr_id),"pr_number":pr["pr_number"],"merged_sha":merge,"merge_verification":v["validation_manifest"]},indent=2))
            return proof
    finally:worker.dispose();pub.dispose()

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--output",type=Path,required=True);p.add_argument("--maven",required=True);p.add_argument("--java",required=True)
    a=p.parse_args();run(a.output.resolve(),a.maven,a.java)
if __name__=="__main__":main()
