"""Durable, tenant-scoped fixture verification dispatcher."""
import argparse,os,threading
from contextlib import contextmanager
from datetime import UTC,datetime
from pathlib import Path
from uuid import UUID,uuid4
from sqlalchemy import create_engine
from services.api.config import postgres_url
from services.api.database import execute
from services.api.directory import worker_directory
from services.worker.replay import read_object,replay,store
from services.worker.protocol import admission,execute_fixture,consume
from services.worker import shadow
from domain.commands import digest
from services.api.fixtures import PRIMARY_TENANT

MAX_DISCARDED_JOBS_PER_CLAIM = 20
DISCARDED = object()

@contextmanager
def tx(engine,tenant):
    with worker_directory().guard(tenant), engine.begin() as c:
        c.exec_driver_sql("SET LOCAL ROLE graft_worker")
        c.exec_driver_sql("SET LOCAL search_path TO graft,pg_catalog")
        execute(c,"SELECT set_config('graft.tenant_id',:tenant,true)",tenant=str(tenant))
        yield c

def permitted(c,inputs):
    row=execute(c,"SELECT state,seed_repo_id,preview_digest,selected_engine_kind,selected_engine_bundle,preview_evaluator_bundle FROM campaign WHERE campaign_id=:id",id=inputs["campaign_id"]).mappings().one_or_none()
    if not row or row["state"] != "active" or (
        row["preview_digest"], row["selected_engine_kind"],
        row["selected_engine_bundle"], row["preview_evaluator_bundle"],
    ) != (
        inputs["preview"], inputs["engine_kind"],
        inputs["engine_bundle"], inputs["evaluator_bundle"],
    ):
        return False
    if any(not execute(c,"SELECT lock_preview_approval(:p,:k)",p=p,k=k).scalar_one() for p,k in [(inputs["engine_kind"],inputs["engine_bundle"]),("evaluator",inputs["evaluator_bundle"])]):return False
    requester=inputs["requester"]
    role=execute(c,"SELECT role FROM membership WHERE issuer=:issuer AND subject=:subject",**requester).scalar_one_or_none()
    if role not in ("admin","campaign_owner"):return False
    rows=execute(c,"""SELECT r.repo_id,g.level FROM repository r JOIN installation i USING(tenant_id,installation_id)
      JOIN repo_grant g USING(tenant_id,repo_id) WHERE r.enabled AND i.enabled AND r.installation_id=101
      AND g.issuer=:issuer AND g.subject=:subject AND r.repo_id=ANY(CAST(:ids AS bigint[]))""",ids=[row["seed_repo_id"],inputs["repo_id"]],**requester).tuples().all()
    grants=dict(rows)
    return row["seed_repo_id"] in grants and grants.get(inputs["repo_id"])=="manage"

def discard(conn, job, reason, attempt=None):
    execute(
        conn,
        """UPDATE work_item SET state='dead',lease_token=NULL,lease_until=NULL,last_error_code=:reason
           WHERE job_id=:id""",
        reason=reason, id=job["job_id"],
    )
    if attempt is not None:
        execute(
            conn,
            """UPDATE attempt SET state='failed',reason=:reason
               WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n
                 AND is_current AND state IN ('planned','verifying')""",
            reason=reason, cid=attempt["campaign_id"], repo=attempt["repo_id"],
            n=attempt["attempt_no"],
        )
    return DISCARDED


def claim(engine, tenant, root, campaign=None):
    for _ in range(MAX_DISCARDED_JOBS_PER_CLAIM):
        leased = claim_one(engine, tenant, root, campaign)
        if leased is not DISCARDED:
            return leased
    return None


def claim_one(engine,tenant,root,campaign):
    with tx(engine,tenant) as c:
        # Tenant advisory lock serializes dispatch quota across workers without taking command privileges.
        execute(c,"SELECT pg_advisory_xact_lock(hashtextextended(:tenant,0))",tenant=str(tenant))
        cap=execute(c,"SELECT (policy->>'max_concurrent_builds')::int FROM tenant").scalar_one()
        leased=execute(c,"SELECT count(*) FROM work_item WHERE state='leased' AND lease_until>now() AND job_class IN ('bulk_verify','interactive_preview')").scalar_one()
        if leased>=cap:return None
        # Campaign lock precedes job lock, matching lifecycle commands.
        cid=execute(c,"""SELECT c.campaign_id FROM campaign c WHERE c.state='active'
          AND (CAST(:cid AS uuid) IS NULL OR c.campaign_id=:cid)
          AND EXISTS(SELECT 1 FROM work_item j WHERE j.kind='verify_attempt' AND j.payload->>'campaign_id'=c.campaign_id::text
          AND ((j.state='queued' AND j.available_at<=now()) OR (j.state='leased' AND j.lease_until<=now())))
          ORDER BY c.created_at,c.campaign_id LIMIT 1 FOR UPDATE SKIP LOCKED""",cid=campaign).scalar_one_or_none()
        if not cid:return None
        job=execute(c,"""SELECT * FROM work_item WHERE kind='verify_attempt' AND job_class='bulk_verify'
          AND payload->>'campaign_id'=:cid AND ((state='queued' AND available_at<=now()) OR (state='leased' AND lease_until<=now()))
          ORDER BY priority DESC,deadline_at,available_at,job_id LIMIT 1 FOR UPDATE SKIP LOCKED""",cid=str(cid)).mappings().one_or_none()
        if not job:return None
        job = dict(job)
        payload = job["payload"]
        if not isinstance(payload, dict) or any(
            type(payload.get(field)) is not int or not 0 < payload[field] <= maximum
            for field, maximum in (("repo_id", 9_007_199_254_740_991), ("attempt", 2_147_483_647))
        ):
            return discard(c, job, "attempt_identity_invalid")
        repo_id, attempt_no = payload["repo_id"], payload["attempt"]
        attempt = execute(
            c,
            "SELECT * FROM attempt WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n FOR UPDATE",
            cid=cid, repo=repo_id, n=attempt_no,
        ).mappings().one_or_none()
        if (
            not attempt or not attempt["is_current"]
            or attempt["state"] not in ("planned", "verifying")
            or attempt["input_manifest"] != payload.get("input_digest")
        ):
            return discard(c, job, "attempt_identity_invalid")
        if job["deadline_at"] is None or job["tries"] >= 5 or job["deadline_at"] <= datetime.now(UTC):
            return discard(c, job, "budget_exceeded", attempt)
        try:
            inputs = read_object(root, attempt["input_manifest"])
            if (
                inputs["tenant_id"], inputs["campaign_id"], inputs["repo_id"], inputs["attempt"],
            ) != (str(tenant), str(cid), repo_id, attempt_no):
                raise ValueError("Attempt manifest identity mismatch")
            allowed = permitted(c, inputs)
        except (FileNotFoundError, KeyError, ValueError, TypeError):
            return discard(c, job, "input_manifest_invalid", attempt)
        if not allowed:
            return discard(c, job, "policy_denied", attempt)
        token=uuid4()
        execute(c,"UPDATE work_item SET state='leased',lease_token=:token,lease_until=now()+interval '2 minutes',tries=tries+1 WHERE job_id=:id",token=token,id=job["job_id"])
        execute(c,"UPDATE attempt SET state='verifying' WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n",cid=cid,repo=repo_id,n=attempt_no)
        job["lease_token"]=token
        return job,inputs

def renew(engine,tenant,job,inputs):
    with tx(engine,tenant) as c:
        execute(c,"SELECT campaign_id FROM campaign WHERE campaign_id=:id FOR UPDATE",id=inputs["campaign_id"])
        if not permitted(c,inputs):return False
        return execute(c,"UPDATE work_item SET lease_until=now()+interval '2 minutes' WHERE job_id=:id AND lease_token=:token AND state='leased' AND lease_until>now() AND deadline_at>now() RETURNING 1",id=job["job_id"],token=job["lease_token"]).scalar_one_or_none()==1

def finish(engine,tenant,root,job,inputs,out):
    if digest(inputs)!=job["payload"]["input_digest"]:
        raise ValueError("Attempt input digest mismatch")
    item=read_object(root,inputs["evidence"])
    seed=read_object(root,inputs["seed"])
    if out["artifacts"].get("seed_index")!=seed["after_index"] or out["artifacts"].get("target_index")!=item["index"]:
        raise ValueError("Index artifact binding mismatch")
    if item["decision"]!="applicable":
        if out["state"]!="needs_review" or out.get("reason")!=(item["reason"] or "unsupported_operation") or out["scope_complete"] is not False or out.get("assessment"):
            raise ValueError("Abstention mismatch")
    else:
        if out["artifacts"].get("plan")!=item["edit_plan"] or out["artifacts"].get("validation")!=item["builds"]["transferred"]["verification"] or out["artifacts"].get("base_comparison")!=item["builds"]["base"]["verification"]:
            raise ValueError("Verification artifact binding mismatch")
        if read_object(root,out["artifacts"]["diff"])!={"diff":item["diff"]}:
            raise ValueError("Diff binding mismatch")
    # Revalidate protocol bindings and content-addressed outputs at the control-plane boundary.
    for pair in out["messages"]:
        req=pair["request"];res=pair["response"]
        if req["job_id"]!=str(job["job_id"]) or req["lease_token"]!=str(job["lease_token"]) or req["campaign_id"]!=inputs["campaign_id"] or req["tenant_id"]!=str(tenant) or req["repo_id"]!=inputs["repo_id"] or req["payload"]["scope_digest"]!=inputs["scope_digest"] or req["payload"]["policy_digest"]!=inputs["policy_digest"] or req["payload"]["tool_digest"]!=inputs["tool_digest"]:raise ValueError("Wrong attempt envelope")
        if req["stage"]!="assess" and (req["attempt"]!=inputs["attempt"] or req["base_sha"]!=inputs["base_sha"]):
            raise ValueError("Attempt or source mismatch")
        if datetime.fromisoformat(req["payload"]["deadline"])!=job["deadline_at"]:
            raise ValueError("Deadline mismatch")
        consume(req,res,root)
    for key in out["artifacts"].values():read_object(root,key)
    if out["state"]=="ready":
        val=read_object(root,out["artifacts"]["validation"])
        if val["edit_plan"]!=out["artifacts"]["plan"] or not val["scope_complete"] or any(x["result"]!="passed" for x in val["checks"]):raise ValueError("Invalid ready result")
        if not any(p["request"]["stage"]=="assess" and p["response"]["payload"].get("output_manifest")==out.get("assessment") for p in out["messages"]):raise ValueError("Missing assessment binding")
    with tx(engine,tenant) as c:
        execute(c,"SELECT campaign_id FROM campaign WHERE campaign_id=:id FOR UPDATE",id=inputs["campaign_id"])
        valid=execute(c,"SELECT 1 FROM work_item WHERE job_id=:id AND lease_token=:token AND state='leased' AND lease_until>clock_timestamp() AND deadline_at>clock_timestamp() FOR UPDATE",id=job["job_id"],token=job["lease_token"]).scalar_one_or_none()
        if not valid or not permitted(c,inputs):return False
        keys=dict(cid=inputs["campaign_id"],repo=inputs["repo_id"],n=inputs["attempt"])
        a=execute(c,"SELECT input_manifest,is_current,state FROM attempt WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n FOR UPDATE",**keys).mappings().one()
        if not a["is_current"] or a["input_manifest"]!=job["payload"]["input_digest"] or a["state"]!="verifying":return False
        receipt_body={"environment":"synthetic-local","input":job["payload"]["input_digest"],"job_id":str(job["job_id"]),"lease_token":str(job["lease_token"]),"result":out}
        shadow_result = shadow.record(c, root, inputs, out)
        if shadow_result is not None:
            receipt_body["shadow_trial"] = shadow_result
        receipt = store(root, receipt_body)
        for kind,key in out["artifacts"].items():
            execute(c,"""INSERT INTO attempt_artifact(tenant_id,campaign_id,repo_id,attempt_no,kind,digest,object_ref)
              VALUES (:tenant,:cid,:repo,:n,:kind,CAST(:key AS graft.sha256_digest),CAST(:key AS text)) ON CONFLICT DO NOTHING""",tenant=tenant,kind=kind,key=key,**keys)
        execute(c,"""UPDATE attempt SET state=:state,reason=:reason,edit_plan=:plan,validation_manifest=:validation,scope_complete=:complete
          WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n""",state=out["state"],reason=out.get("reason"),plan=out["artifacts"].get("plan"),validation=out["artifacts"].get("validation"),complete=out["scope_complete"],**keys)
        if out.get("assessment"):
            execute(c,"INSERT INTO fixture_assessment(tenant_id,campaign_id,repo_id,attempt_no,manifest_digest) VALUES (:tenant,:cid,:repo,:n,:key) ON CONFLICT DO NOTHING",tenant=tenant,key=out["assessment"],**keys)
        execute(c,"""INSERT INTO fixture_workflow_receipt(tenant_id,campaign_id,repo_id,attempt_no,job_id,manifest_digest)
          VALUES (:tenant,:cid,:repo,:n,:job,:receipt)""",tenant=tenant,job=job["job_id"],receipt=receipt,**keys)
        execute(c,"UPDATE work_item SET state='done',lease_token=NULL,lease_until=NULL,last_error_code=NULL WHERE job_id=:id",id=job["job_id"])
        return True

def fail(engine,tenant,job,inputs):
    with tx(engine,tenant) as c:
        execute(c,"SELECT campaign_id FROM campaign WHERE campaign_id=:id FOR UPDATE",id=inputs["campaign_id"])
        state=execute(c,"""UPDATE work_item SET state=CASE WHEN tries>=5 THEN 'dead' ELSE 'queued' END,lease_token=NULL,lease_until=NULL,
           available_at=now()+interval '10 seconds',last_error_code='runtime_unavailable' WHERE job_id=:id AND lease_token=:token AND state='leased' AND lease_until>now() RETURNING state""",id=job["job_id"],token=job["lease_token"]).scalar_one_or_none()
        if state=="dead":execute(c,"UPDATE attempt SET state='failed',reason='runtime_unavailable' WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n AND is_current",cid=inputs["campaign_id"],repo=inputs["repo_id"],n=inputs["attempt"])

def run(engine,tenant,root,maven,java,campaign,limit=20):
    admission(os.environ.get("GRAFT_ENVIRONMENT"),"fixture-native")
    cache={};done=0
    for _ in range(limit):
        leased=claim(engine,tenant,root,campaign)
        if not leased:break
        job,inputs=leased;stop=threading.Event();lost=threading.Event()
        def heartbeat():
            while not stop.wait(20):
                try:
                    if not renew(engine,tenant,job,inputs):lost.set();return
                except Exception:lost.set();return
        thread=threading.Thread(target=heartbeat,daemon=True);thread.start()
        try:
            key=inputs["policy_digest"],inputs["engine_bundle"]
            if key not in cache:
                cache[key]=replay(root,maven,java,tenant_policy=read_object(root,key[0]),engine_bundle=key[1])
            out=execute_fixture(root,job,inputs,cache[key])
            if not lost.is_set() and finish(engine,tenant,root,job,inputs,out):done+=1
        except Exception:
            fail(engine,tenant,job,inputs);raise
        finally:stop.set();thread.join()
    return done

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--campaign",type=UUID);p.add_argument("--output",type=Path,required=True);p.add_argument("--maven",required=True);p.add_argument("--java",required=True)
    a=p.parse_args();admission(os.environ.get("GRAFT_ENVIRONMENT"),"fixture-native")
    e=create_engine(postgres_url(os.environ["GRAFT_WORKER_DATABASE_URL"]))
    try:print({"completed":run(e,PRIMARY_TENANT,a.output.resolve(),a.maven,a.java,a.campaign)})
    finally:e.dispose()
if __name__=="__main__":main()
