"""Recorded campaign workflow gate, including an actual offline Maven replay."""
import argparse
import json
import os
from pathlib import Path
from uuid import UUID,uuid4
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from services.api.app import create_app
from services.api.config import Config,postgres_url
from services.api.database import execute
from services.api.fixtures import PRIMARY_TENANT
from services.worker.workflow import run,tx
from services.worker.replay import read_object

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--maven",required=True)
    p.add_argument("--java",required=True)
    a=p.parse_args()
    if os.environ.get("GRAFT_ENVIRONMENT")!="development":p.error("Recorded fixture only")
    root=a.output.resolve()
    ready=json.loads((root/"demo.json").read_text())["campaign"]
    cid=UUID(ready["id"])
    cfg=Config(database_url=os.environ["GRAFT_TEST_DATABASE_URL"],session_secret="week5-local-gate-fixture-session-only",
        environment="development",identity_mode="development",preview_evidence_directory=root)
    e=create_engine(postgres_url(os.environ["GRAFT_WORKER_DATABASE_URL"]))
    try:
        with TestClient(create_app(cfg)) as c:
            session=c.post("/dev/session",json={"fixture":"owner"});session.raise_for_status()
            h={"X-CSRF-Token":session.json()["csrf_token"],"Idempotency-Key":str(uuid4())}
            path=f"/v1/campaigns/{cid}"
            if ready["state"]!="draft":raise RuntimeError("Provider gate must first create a fresh draft")
            body={"action":"activate","expected_revision":ready["revision"],"preview_digest":ready["preview_digest"],"reason":"Recorded Week 5 verification acceptance"}
            r=c.post(path+"/actions",json=body,headers=h)
            if r.status_code!=200:raise RuntimeError(r.text)
            active=r.json()
            assert c.post(path+"/actions",json=body,headers=h).json()==active
            completed=run(e,PRIMARY_TENANT,root,a.maven,a.java,cid)
            assert completed==3
            attempts={}
            for repo in (102,103,104,105):
                r=c.get(path+f"/targets/{repo}/attempts");r.raise_for_status()
                attempts[str(repo)]=r.json()["items"]
            assert attempts["102"][0]["state"]=="ready" and attempts["102"][0]["scope_complete"]
            assert attempts["103"][0]["reason"]=="ambiguous_binding"
            assert not attempts["104"]
            assert attempts["105"][0]["reason"]=="unresolved_dependency"
            with tx(e,PRIMARY_TENANT) as conn:
                assessment=execute(conn,"SELECT manifest_digest FROM fixture_assessment WHERE campaign_id=:id",id=cid).scalar_one()
                refs=execute(conn,"SELECT repo_id,attempt_no,kind,digest FROM attempt_artifact WHERE campaign_id=:id ORDER BY repo_id,kind",id=cid).mappings().all()
                receipts=execute(conn,"SELECT repo_id,attempt_no,manifest_digest FROM fixture_workflow_receipt WHERE campaign_id=:id ORDER BY repo_id",id=cid).mappings().all()
            assert len(receipts)==3
            assert read_object(root,assessment)["result"]=="present"
            proof={"campaign":active,"completed":completed,"attempts":attempts,"assessment_digest":assessment,
                "artifact_registry":[dict(x) for x in refs],"workflow_receipts":[dict(x) for x in receipts],"runner":"fixture-native","production_qualified":False}
            (root/"workflow-demo.json").write_text(json.dumps(proof,indent=2))
            print(json.dumps({"campaign_id":str(cid),"completed":completed,"assessment":assessment,
                "orders_validation":attempts["102"][0]["validation_manifest"],"decisions":{k:[a["state"] for a in v] for k,v in attempts.items()}},indent=2))
    finally:e.dispose()
if __name__=="__main__":main()
