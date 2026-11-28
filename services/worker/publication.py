"""Recorded-only publication and reconciliation. No live write authority."""
import argparse
import os
import io
import tarfile
import subprocess
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
from sqlalchemy import create_engine
from domain.artifacts import read_blob, store_blob
from domain.commands import digest
from services.api.config import postgres_url
from services.api.database import execute, json_value
from services.api.directory import worker_directory
from services.api.fixtures import PRIMARY_TENANT
from services.worker.fixtures import generate, git, SEED_PATHS
from services.worker.replay import read_object, store, validate_manifest
from services.worker.workflow import permitted
from adapters.recorded_publication import RecordedProvider, Conflict, LostResponse

@contextmanager
def tx(engine, tenant, epoch=None):
    with worker_directory().guard(tenant, epoch), engine.begin() as c:
        c.exec_driver_sql("SET LOCAL ROLE graft_publisher")
        c.exec_driver_sql("SET LOCAL search_path TO graft,pg_catalog,pg_temp")
        execute(c,"SELECT set_config('graft.tenant_id',:t,true)",t=str(tenant))
        execute(c,"SELECT lock_publication_tenant()")
        yield c

def verify_role(engine):
    with engine.connect() as c:
        ok=execute(c,"""SELECT NOT(rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
            AND pg_has_role(current_user,'graft_publisher','MEMBER')
            AND NOT pg_has_role(current_user,'graft_command','MEMBER')
            AND NOT pg_has_role(current_user,'graft_worker','MEMBER')
            AND NOT pg_has_role(current_user,'graft_approver','MEMBER')
            AND NOT pg_has_role(current_user,(SELECT nspowner FROM pg_namespace WHERE nspname='graft'),'MEMBER')
            FROM pg_roles WHERE rolname=current_user""").scalar_one()
        if not ok:raise ValueError("Dedicated limited publisher login required")

def admission(environment,mode):
    if environment!="development" or mode!="recorded":
        raise ValueError("Live publication disabled until authorized staging and VM qualification")

def archive_commit(root, provider, repo_path, sha):
    archive=subprocess.run(["git","-C",str(repo_path),"archive","--format=tar",sha],capture_output=True,check=True).stdout
    key=store_blob(root,archive)
    tree=git(repo_path,"rev-parse",sha+"^{tree}")
    provider.register_commit(sha,tree,key)
    return dict(sha=sha,tree=tree,archive=key)

def candidate(root,provider,a,inputs):
    # Reconstruct only the enrolled synthetic repo, not arbitrary customer code.
    evidence=read_object(root,inputs["evidence"])
    val=read_object(root,a["validation_manifest"])
    validate_manifest(val,"validation-manifest")
    plan=read_object(root,a["edit_plan"]);validate_manifest(plan,"edit-plan")
    if (not a["scope_complete"] or not val["scope_complete"] or val["build_mode"]!="candidate"
        or val["base_sha"]!=a["base_sha"] or val["edit_plan"]!=a["edit_plan"]
        or val["policy_digest"]!=a["policy_digest"] or val["tool_digest"]!=a["tool_digest"]
        or val["build_profile"]!=inputs["profile"] or any(x["result"]!="passed" for x in val["checks"])
        or {x["name"] for x in val["checks"]}!={"compile","unit","behavior"}
        or evidence["edit_plan"]!=a["edit_plan"] or evidence["builds"]["transferred"]["verification"]!=a["validation_manifest"]
        or plan["abstentions"] or not plan["operations"]):
        raise ValueError("Unverified candidate")
    if any((op.get("path") or op.get("site",{}).get("path")) not in SEED_PATHS or op["kind"] not in ("replace_method","update_maven_property") for op in plan["operations"]):
        raise ValueError("Out of scope edit")
    with TemporaryDirectory() as tmp:
        path,base,_=generate(Path(tmp))[a["repo_id"]]
        if base!=a["base_sha"]:raise ValueError("Base differs from enrolled fixture")
        b=archive_commit(root,provider,path,base)
        if b["archive"]!=inputs["source"][0]["archive_digest"]:raise ValueError("Source archive mismatch")
        subprocess.run(["git","-C",str(path),"apply","--index","-"],input=(evidence["diff"]+"\n").encode(),check=True,capture_output=True)
        if git(path,"write-tree")!=val["tested_tree_sha"]:raise ValueError("Tested tree mismatch")
        changed=set(git(path,"diff","--cached","--name-only").splitlines())
        if not changed or not changed<=set(SEED_PATHS):raise ValueError("Unexpected changed paths")
        git(path,"commit","-qm","Deterministic candidate")
        head=git(path,"rev-parse","HEAD")
        return archive_commit(root,provider,path,head),len(changed)

def attempt_row(c,cid,repo,n):
    return execute(c,"""SELECT a.*,t.branch,t.required_checks,t.build_profile,r.owner_team,r.installation_id,
        c.state AS campaign_state,c.seed_repo_id,c.seed_pr_number,c.seed_after,c.policy_snapshot,c.preview_evaluator_bundle
        FROM attempt a JOIN target t USING(tenant_id,campaign_id,repo_id)
        JOIN campaign c USING(tenant_id,campaign_id) JOIN repository r USING(tenant_id,repo_id)
        WHERE a.campaign_id=:cid AND a.repo_id=:repo AND a.attempt_no=:n""",cid=cid,repo=repo,n=n).mappings().one()

def reserved(c,cid,repo,n):
    return execute(c,"""SELECT p.*,i.manifest_digest,i.writer_epoch,i.blocked_reason FROM pull_request p
        JOIN fixture_publication_intent i USING(tenant_id,pr_id)
        WHERE p.campaign_id=:cid AND p.repo_id=:repo AND p.attempt_no=:n ORDER BY p.created_at DESC LIMIT 1""",cid=cid,repo=repo,n=n).mappings().one_or_none()

def blocked(c,pr,reason):
    execute(c,"UPDATE fixture_publication_intent SET blocked_reason=:reason WHERE pr_id=:id",id=pr,reason=reason)

def audit(c,tenant,action,resource):
    execute(c,"INSERT INTO audit_event(tenant_id,event_id,actor,action,resource) VALUES (:t,:id,'recorded-publisher',:action,CAST(:body AS jsonb))",t=tenant,id=uuid4(),action=action,body=json_value(resource))

def reserve(engine,tenant,root,cid,repo,n,epoch=1):
    provider=RecordedProvider(root,tenant,repo)
    with tx(engine,tenant,epoch) as c:
        a=attempt_row(c,cid,repo,n)
        old=reserved(c,cid,repo,n)
        if old:return old["pr_id"]
        if a["state"]!="ready" or not a["is_current"] or not a["scope_complete"]:return None
        if not execute(c,"SELECT lock_publication_repository(:repo)",repo=repo).scalar_one():return None
        inputs=read_object(root,a["input_manifest"])
        if not permitted(c,inputs) or execute(c,"SELECT policy_digest FROM tenant").scalar_one()!=a["policy_digest"]:return None
        if a["engine_kind"]!="rule_baseline" or a["installation_id"]!=101:return None
        if execute(c,"SELECT 1 FROM pull_request WHERE campaign_id=:cid AND repo_id=:repo AND state IN ('publishing','open','merged')",cid=cid,repo=repo).first():return None
        # Count reservations (including open drafts) before remote writes.
        counts=execute(c,"""SELECT count(*) FILTER(WHERE p.repo_id=:repo) AS repo_count,count(*) FILTER(WHERE r.owner_team=:team) AS team_count
            FROM pull_request p JOIN repository r USING(tenant_id,repo_id) WHERE p.state IN ('publishing','open')""",repo=repo,team=a["owner_team"]).mappings().one()
        policy=a["policy_snapshot"]
        if counts["repo_count"]>=policy["max_open_drafts_per_repo"] or counts["team_count"]>=policy["max_open_drafts_per_team"]:return None
        provider.enroll(a["base_sha"],epoch)
        remote=provider.status()
        if not remote["enabled"] or remote["epoch"]!=epoch:return None
        if remote["base"]!=a["base_sha"]:
            stale(c,root,a,inputs,remote["base"]);return None
        head,changed=candidate(root,provider,a,inputs)
        if changed>policy["max_changed_files"]:return None
        lane=execute(c,"SELECT * FROM publication_lane WHERE repo_id=:repo AND base_branch=:branch FOR UPDATE",repo=repo,branch=a["branch"]).mappings().one_or_none()
        if lane and (lane["intent_pr_id"] is not None or lane["writer_epoch"]>epoch):return None
        pr=uuid5(NAMESPACE_URL,f"graft:{tenant}:{cid}:{repo}:{n}")
        branch=f"graft/{cid.hex}/{repo}/{n}"
        manifest={"environment":"synthetic-local","tenant_id":str(tenant),"campaign_id":str(cid),"repo_id":repo,"attempt":n,"pr_id":str(pr),"branch":branch,"base_branch":a["branch"],"base_sha":a["base_sha"],
            "published_sha":head["sha"],"tested_tree":head["tree"],"source_archive":head["archive"],"edit_plan":a["edit_plan"],"validation_manifest":a["validation_manifest"],"input_manifest":a["input_manifest"],"writer_epoch":epoch,
            "body":f"Draft only. Reviewed seed repo {a['seed_repo_id']} PR #{a['seed_pr_number']} at {a['seed_after']}. Modules: billing, ledger. Rule bundle {a['engine_bundle']}. Plan {a['edit_plan']}; validation {a['validation_manifest']}; tested tree {head['tree']}. Review the diff and required checks before merging."}
        key=store(root,manifest)
        execute(c,"""INSERT INTO pull_request(tenant_id,pr_id,campaign_id,repo_id,attempt_no,publication_branch,state,published_sha)
            VALUES (:t,:pr,:cid,:repo,:n,:branch,'publishing',:head)""",t=tenant,pr=pr,cid=cid,repo=repo,n=n,branch=branch,head=head["sha"])
        execute(c,"INSERT INTO fixture_publication_intent(tenant_id,pr_id,manifest_digest,writer_epoch) VALUES (:t,:pr,:key,:epoch)",t=tenant,pr=pr,key=key,epoch=epoch)
        execute(c,"""INSERT INTO publication_lane(tenant_id,repo_id,base_branch,intent_pr_id,writer_epoch) VALUES (:t,:repo,:branch,:pr,:epoch)
            ON CONFLICT(tenant_id,repo_id,base_branch) DO UPDATE SET intent_pr_id=excluded.intent_pr_id,writer_epoch=excluded.writer_epoch""",t=tenant,repo=repo,branch=a["branch"],pr=pr,epoch=epoch)
        audit(c,tenant,"publication.intent",{"pr_id":str(pr),"manifest":key})
        return pr

def stale(c,root,a,inputs,new_base):
    # Week 5 only supports its enrolled source. Reserve a successor pinned to
    # the observed base, but never pretend that old verification applies.
    execute(c,"UPDATE attempt SET state='superseded',is_current=false,reason='base_changed' WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n",cid=a["campaign_id"],repo=a["repo_id"],n=a["attempt_no"])
    next_no=a["attempt_no"]+1
    new={**inputs,"attempt":next_no,"base_sha":new_base,"previous_input":a["input_manifest"],"requires_new_verification":True}
    new.pop("evidence",None);new.pop("source",None)
    key=store(root,new)
    execute(c,"""INSERT INTO attempt(tenant_id,campaign_id,repo_id,attempt_no,base_sha,engine_kind,engine_bundle,policy_digest,tool_digest,input_manifest,state,reason)
       VALUES (:t,:cid,:repo,:n,:base,:kind,:bundle,:policy,:tool,:key,'needs_review','base_changed_reverification_required')""",
       t=a["tenant_id"],cid=a["campaign_id"],repo=a["repo_id"],n=next_no,base=new_base,kind=a["engine_kind"],bundle=a["engine_bundle"],policy=a["policy_digest"],tool=a["tool_digest"],key=key)

def files(root,commit):
    # Bounded, non-executing comparison of the entire archived tree.
    data=read_blob(root,commit["archive"],max_bytes=64*1024*1024)
    result={}
    with tarfile.open(fileobj=io.BytesIO(data),mode="r:") as tar:
        for member in tar:
            if member.isdir():continue
            p=PurePosixPath(member.name)
            if p.is_absolute() or ".." in p.parts or not member.isfile() or member.name in result or len(result)>=10000:raise ValueError("Unsupported tree")
            result[member.name]=(member.mode,tar.extractfile(member).read())
    return result

def verification(root,provider,a,intent,head,checked,context,revision=None,*,checks=None):
    commit=provider.commit(checked)
    published=provider.commit(intent["published_sha"])
    if not commit or not published:raise ValueError("Unknown checked tree")
    old,new=files(root,published),files(root,commit)
    changed=sorted(k for k in old.keys()|new.keys() if old.get(k)!=new.get(k))
    # Conservative fixture equivalence: identical executable/configuration inputs;
    # only README.md may differ. A real source change needs a qualified new run.
    equivalent=set(changed)<= {"README.md"}
    if checks is None:
        checks = provider.checks(checked, context)
    reports=[{"name":"source_equivalence","result":"passed" if equivalent else "unresolved","changed_paths":changed}]
    for required in a["required_checks"]:
        if context not in required["contexts"]:continue
        match=[x for x in checks if x["name"]==required["name"] and x["app"]==required["provider_app_id"] and x["source"]==required["source"] and x["workflow_path"]==required.get("workflow_path","") and x["workflow_blob_sha"]==required.get("workflow_blob_sha","")]
        reports.append({"name":required["name"],"result":match[0]["result"] if len(match)==1 else "unresolved"})
    outcome="failed" if any(x["result"]=="failed" for x in reports) else "passed" if all(x["result"]=="passed" for x in reports) else "unresolved"
    key=store(root,{"environment":"synthetic-local","provider_revision":revision,"head_sha":head,"checked_sha":checked,"check_context":context,"checked_tree":commit["tree"],"source_archive":commit["archive"],"candidate_validation":a["validation_manifest"],"edit_plan":a["edit_plan"],"evaluator_bundle":a["preview_evaluator_bundle"],"reports":reports,"result":outcome})
    return key,outcome

def observe(c,tenant,root,provider,a,p,intent,remote):
    if remote["intent"]!=str(p["pr_id"]):raise Conflict("remote_intent_mismatch")
    # Remote PR identity and branch head are authoritative.
    execute(c,"UPDATE pull_request SET state=:state,pr_number=:number,current_head_sha=:head,merge_sha=:merge WHERE pr_id=:pr",
        state=remote["state"],number=remote["number"],head=remote["head"],merge=remote["merge_sha"],pr=p["pr_id"])
    checks=[]
    for context, checked, reports in remote["checks"]:
        key,result=verification(root,provider,a,intent,remote["head"],checked,context,remote["revision"],checks=reports)
        execute(c,"""INSERT INTO pr_head_verification(tenant_id,pr_id,head_sha,checked_sha,check_context,validation_manifest,result)
            VALUES (:t,:pr,:head,:checked,:context,:key,:result) ON CONFLICT DO NOTHING""",
            t=tenant,pr=p["pr_id"],head=remote["head"],checked=checked,context=context,key=key,result=result)
        checks.append({"context":context,"checked_sha":checked,"manifest":key,"result":result})
    receipt=store(root,{"environment":"synthetic-local","pr_id":str(p["pr_id"]),"revision":remote["revision"],"head":remote["head"],"state":remote["state"],"merge_sha":remote["merge_sha"],"checks":checks})
    execute(c,"""INSERT INTO fixture_pr_observation(tenant_id,pr_id,provider_revision,manifest_digest,checks)
        VALUES (:t,:pr,:rev,:key,CAST(:checks AS jsonb))
        ON CONFLICT (tenant_id,pr_id,provider_revision) DO UPDATE SET checks=excluded.checks
        WHERE fixture_pr_observation.checks IS NULL""",
        t=tenant,pr=p["pr_id"],rev=remote["revision"],key=receipt,checks=json_value(checks))
    if remote["state"]=="closed" and a["is_current"] and a["state"]=="ready":
        execute(c,"UPDATE attempt SET state='deferred',reason='provider_closed' WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n",cid=a["campaign_id"],repo=a["repo_id"],n=a["attempt_no"])
    execute(c,"UPDATE publication_lane SET intent_pr_id=NULL WHERE intent_pr_id=:pr",pr=p["pr_id"])
    blocked(c,p["pr_id"],"maintainer_head" if remote["state"]=="open" and remote["head"]!=intent["published_sha"] else None)

def advance(engine,tenant,root,cid,repo,n,epoch=1,lose_response=False,allow_write=True):
    provider=RecordedProvider(root,tenant,repo)
    with tx(engine,tenant,epoch if allow_write else None) as c:
        a=attempt_row(c,cid,repo,n);p=reserved(c,cid,repo,n)
        if not p or p["state"]=="abandoned":return None
        intent=read_object(root,p["manifest_digest"])
        if intent["pr_id"]!=str(p["pr_id"]) or intent["tenant_id"]!=str(tenant) or intent["input_manifest"]!=a["input_manifest"]:raise ValueError("Intent binding mismatch")
        available=execute(c,"SELECT lock_publication_repository(:repo)",repo=repo).scalar_one()
        if not available:blocked(c,p["pr_id"],"installation_revoked");return "blocked"
        status,ref,remote=provider.snapshot(intent["branch"])
        if not status["enabled"]:blocked(c,p["pr_id"],"installation_revoked");return "blocked"
        if remote:
            if not ref or ref["intent"]!=intent["pr_id"] or remote["intent"]!=intent["pr_id"] or ref["head"]!=remote["head"]:
                blocked(c,p["pr_id"],"remote_branch_mismatch");return "blocked"
            observe(c,tenant,root,provider,a,p,intent,remote)
            if remote["state"]=="open" and status["base"]!=a["base_sha"] and a["is_current"]:
                stale(c,root,a,read_object(root,a["input_manifest"]),status["base"])
                blocked(c,p["pr_id"],"base_changed_open_draft")
            return remote["state"]
        if p["state"]!="publishing":blocked(c,p["pr_id"],"provider_pr_missing");return "blocked"
        inputs=read_object(root,a["input_manifest"])
        if ref and (ref["head"]!=intent["published_sha"] or ref["intent"]!=intent["pr_id"]):
            blocked(c,p["pr_id"],"maintainer_head");return "blocked"
        if a["campaign_state"]=="canceled" or a["state"]=="declined" or status["base"]!=a["base_sha"]:
            execute(c,"UPDATE pull_request SET state='abandoned' WHERE pr_id=:pr",pr=p["pr_id"])
            execute(c,"UPDATE publication_lane SET intent_pr_id=NULL WHERE intent_pr_id=:pr",pr=p["pr_id"])
            if status["base"]!=a["base_sha"] and a["is_current"]:stale(c,root,a,inputs,status["base"])
            return "abandoned"
        if not allow_write:return "pending"
        lane=execute(c,"SELECT writer_epoch,intent_pr_id FROM publication_lane WHERE repo_id=:repo AND base_branch=:branch",repo=repo,branch=a["branch"]).mappings().one()
        if (not permitted(c,inputs) or execute(c,"SELECT policy_digest FROM tenant").scalar_one()!=a["policy_digest"]
            or a["state"]!="ready" or not a["is_current"] or epoch!=intent["writer_epoch"] or lane["writer_epoch"]!=epoch or lane["intent_pr_id"]!=p["pr_id"]):
            blocked(c,p["pr_id"],"authorization_or_epoch_changed");return "blocked"
        try:
            remote=provider.publish(intent,expected_head=ref["head"] if ref else None,lose_response=lose_response)
        except Conflict as error:
            blocked(c,p["pr_id"],str(error));return "blocked"
        observe(c,tenant,root,provider,a,p,intent,remote);return remote["state"]

def drain(engine,tenant,root,campaign=None,epoch=1,limit=100):
    verify_role(engine)
    with tx(engine,tenant) as c:
        rows=execute(c,"""SELECT a.campaign_id,a.repo_id,a.attempt_no FROM attempt a JOIN campaign c USING(tenant_id,campaign_id)
            WHERE a.repo_id=102 AND (CAST(:cid AS uuid) IS NULL OR a.campaign_id=:cid)
            AND ((a.is_current AND a.state='ready' AND c.state='active') OR EXISTS(SELECT 1 FROM pull_request p WHERE p.campaign_id=a.campaign_id AND p.repo_id=a.repo_id AND p.attempt_no=a.attempt_no AND p.state IN ('publishing','open','merged')))
            ORDER BY a.created_at LIMIT :limit""",cid=campaign,limit=limit).tuples().all()
    outcomes=[]
    for cid,repo,n in rows:
        if reserve(engine,tenant,root,cid,repo,n,epoch):
            outcomes.append((str(cid),repo,n,advance(engine,tenant,root,cid,repo,n,epoch)))
    return outcomes

def drain_hints(engine,tenant,root,limit=100):
    verify_role(engine)
    done=0
    for _ in range(limit):
        token=uuid4()
        with tx(engine,tenant) as c:
            job=execute(c,"""SELECT * FROM work_item WHERE kind='github_pr_reconcile' AND job_class='publication'
               AND ((state='queued' AND available_at<=now()) OR (state='leased' AND lease_until<=now()))
               ORDER BY priority DESC,available_at,job_id LIMIT 1 FOR UPDATE SKIP LOCKED""").mappings().one_or_none()
            if not job:break
            if job["tries"]>=5:
                execute(c,"UPDATE work_item SET state='dead',lease_token=NULL,lease_until=NULL,last_error_code='retry_exhausted' WHERE job_id=:id",id=job["job_id"]);continue
            execute(c,"UPDATE work_item SET state='leased',lease_token=:token,lease_until=now()+interval '2 minutes',tries=tries+1 WHERE job_id=:id",id=job["job_id"],token=token)
            repo=job["payload"]["repo_id"]
            rows=execute(c,"""SELECT p.campaign_id,p.attempt_no FROM pull_request p JOIN repository r USING(tenant_id,repo_id)
              WHERE p.repo_id=:repo AND r.installation_id=:installation AND p.state IN ('publishing','open','merged')
                AND (CAST(:number AS bigint) IS NULL OR p.pr_number=:number OR p.state='publishing')""",repo=repo,installation=job["payload"]["installation_id"],number=job["payload"].get("pr_number")).tuples().all()
        try:
            if repo==102:
                for cid,n in rows:advance(engine,tenant,root,cid,repo,n,allow_write=False)
            with tx(engine,tenant) as c:
                execute(c,"UPDATE work_item SET state='done',lease_token=NULL,lease_until=NULL WHERE job_id=:id AND lease_token=:token AND lease_until>now()",id=job["job_id"],token=token)
            done+=1
        except (OSError,ValueError,Conflict):
            with tx(engine,tenant) as c:
                execute(c,"UPDATE work_item SET state='queued',lease_token=NULL,lease_until=NULL,available_at=now()+interval '10 seconds',last_error_code='provider_reconcile_failed' WHERE job_id=:id AND lease_token=:token",id=job["job_id"],token=token)
    return done

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--output",type=Path,required=True);p.add_argument("--campaign",type=UUID);p.add_argument("--epoch",type=int,default=1)
    a=p.parse_args();admission(os.environ.get("GRAFT_ENVIRONMENT"),os.environ.get("GRAFT_GITHUB_MODE"))
    e=create_engine(postgres_url(os.environ["GRAFT_PUBLISHER_DATABASE_URL"]))
    try:print({"reconciled_hints":drain_hints(e,PRIMARY_TENANT,a.output.resolve()),"publication":drain(e,PRIMARY_TENANT,a.output.resolve(),a.campaign,a.epoch)})
    finally:e.dispose()
if __name__=="__main__":main()
