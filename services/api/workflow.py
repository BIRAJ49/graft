"""Revision-checked campaign orchestration; no provider publication."""
from uuid import uuid4
from fastapi.encoders import jsonable_encoder
from domain.commands import Problem,not_found,forbidden,require_revision
from services.api import campaigns
from services.api.database import execute,json_value,audit,repository
from services.worker.replay import read_object,store

FIELDS="""attempt_no AS attempt,repo_id,base_sha,state,engine_kind,engine_bundle,
 policy_digest,tool_digest,edit_plan,validation_manifest,scope_complete,reason,created_at"""

def clean(row):
    return jsonable_encoder({k:v for k,v in row.items() if v is not None})

def conflict(code,message): raise Problem(409,code,message)

def approvals(conn,row):
    for purpose,key in [(row["selected_engine_kind"],row["selected_engine_bundle"]),("evaluator",row["preview_evaluator_bundle"])]:
        if key and not execute(conn,"SELECT lock_preview_approval(:purpose,:key)",purpose=purpose,key=key).scalar_one():
            conflict("bundle_unavailable","A pinned engine or evaluator is withdrawn.")

def load_preview(config,row):
    if config.environment!="development" or not config.preview_evidence_directory:
        raise Problem(503,"runner_unavailable","No qualified production runner or local evidence store configured.")
    try:
        m=read_object(config.preview_evidence_directory,row["preview_digest"])
        if row["preview_manifest_ref"]!=row["preview_digest"] or m["campaign_id"]!=str(row["campaign_id"]) or m["evaluator"]!=row["preview_evaluator_bundle"] or m["criteria"]!=row["fix_criteria_digest"]:
            raise ValueError()
        scope=read_object(config.preview_evidence_directory,m["scope"])
        if scope["engine_bundle"]!=row["selected_engine_bundle"] or scope.get("shadow_ranker_bundle")!=row["selected_shadow_ranker_bundle"] or scope["policy_digest"]!=row["policy_digest"] or scope["seed_before"]!=row["seed_before"] or scope["seed_after"]!=row["seed_after"]:
            raise ValueError()
        return m
    except (ValueError,KeyError,OSError,TypeError):
        conflict("preview_evidence_invalid","The sealed preview evidence is missing or inconsistent.")

def allocate(conn,p,row,target,manifest,config,number):
    cid=row["campaign_id"]; repo=target["repo_id"]
    entry=next((x for x in manifest["targets"] if x["repo_id"]==repo),None)
    pin=next((x for x in manifest["target_revisions"] if x["repo_id"]==repo),None)
    if not entry or not pin or pin["sha"]!=target["indexed_sha"] or entry["profile"]!=target["build_profile"]:
        conflict("preview_evidence_invalid","Target revision does not match preview.")
    obj={"version":1,"tenant_id":str(p.tenant_id),"campaign_id":str(cid),"repo_id":repo,"attempt":number,
         "preview":row["preview_digest"],"scope_digest":row["preview_digest"],"base_sha":pin["sha"],
         "profile":entry["profile"],"evidence":entry["evidence"],"seed":manifest["seed"],
         "tool_digest":manifest["tool"],"policy_digest":row["policy_digest"],"engine_kind":row["selected_engine_kind"],
         "engine_bundle":row["selected_engine_bundle"],"evaluator_bundle":row["preview_evaluator_bundle"],
         "criteria":row["fix_criteria_digest"],"source":manifest.get("provider_sources",{}).get(str(repo),[]),
         "requester":{"issuer":p.claims.issuer,"subject":p.claims.subject}}
    if row["selected_shadow_ranker_bundle"]:
        obj["shadow_ranker_bundle"] = row["selected_shadow_ranker_bundle"]
    if not obj["source"] or obj["source"][0]["sha"]!=pin["sha"]:
        conflict("source_pins_required","Refresh the draft using the provider-pinned preview worker.")
    key=store(config.preview_evidence_directory,obj)
    execute(conn,"""INSERT INTO attempt(tenant_id,campaign_id,repo_id,attempt_no,base_sha,engine_kind,engine_bundle,policy_digest,tool_digest,input_manifest,state)
      VALUES (:tenant,:cid,:repo,:n,:base,:kind,:bundle,:policy,:tool,:key,'planned')""",
      tenant=p.tenant_id,cid=cid,repo=repo,n=number,base=pin["sha"],kind=obj["engine_kind"],bundle=obj["engine_bundle"],policy=obj["policy_digest"],tool=obj["tool_digest"],key=key)
    payload={"campaign_id":str(cid),"repo_id":repo,"attempt":number,"input_digest":key}
    execute(conn,"""INSERT INTO work_item(tenant_id,job_id,operation_key,kind,job_class,priority,deadline_at,payload,state)
      VALUES (:tenant,:job,:op,'verify_attempt','bulk_verify',10,now()+interval '1 day',CAST(:payload AS jsonb),'queued')""",
      tenant=p.tenant_id,job=uuid4(),op=f"verify:{cid}:{repo}:{number}:{key}",payload=json_value(payload))

def action(conn,p,row,body,config):
    require_revision(row["revision"],body["expected_revision"])
    cid=row["campaign_id"]; act=body["action"]; state=row["state"]
    if act=="activate":
        if state!="draft" or not row["preview_ready"] or row["preview_digest"]!=body["preview_digest"]:
            conflict("preview_unresolved","Activation requires the current resolved preview.")
        if execute(conn,"SELECT policy_digest FROM tenant").scalar_one()!=row["policy_digest"]:
            conflict("stale_policy","Refresh the draft to the current policy.")
        approvals(conn,row)
        if row["selected_engine_kind"]!="rule_baseline":
            conflict("runner_unavailable","Only the recorded rule baseline is supported.")
        m=load_preview(config,row)
        targets=execute(conn,"SELECT * FROM target WHERE campaign_id=:id ORDER BY repo_id",id=cid).mappings().all()
        for r in [row["seed_repo_id"]]+[t["repo_id"] for t in targets]:
            if not repository(conn,r)["available"]: conflict("repository_disabled","A scoped repository is disabled.")
        if row["policy_snapshot"]["max_concurrent_builds"]<1: conflict("quota_exceeded","No build capacity.")
        execute(conn,"""INSERT INTO campaign_scope(tenant_id,campaign_id,scope_digest,manifest_ref,evaluator_bundle,engine_kind,engine_bundle,shadow_ranker_bundle,fix_criteria,fix_criteria_digest)
          SELECT tenant_id,campaign_id,preview_digest,preview_manifest_ref,preview_evaluator_bundle,selected_engine_kind,selected_engine_bundle,selected_shadow_ranker_bundle,fix_criteria,fix_criteria_digest FROM campaign WHERE campaign_id=:id""",id=cid)
        for t in targets:
            if t["decision"] in ("applicable","needs_review"):
                allocate(conn,p,row,t,m,config,1)
        new="active"
    elif act=="pause" and state=="active":
        new="paused"
        execute(conn,"""UPDATE work_item SET state='queued',lease_token=NULL,lease_until=NULL,available_at=now()
          WHERE payload->>'campaign_id'=:id AND kind='verify_attempt' AND state='leased'""",id=str(cid))
    elif act=="resume" and state=="paused":
        approvals(conn,row);new="active"
    elif act=="cancel" and state in ("draft","active","paused"):
        new="canceled"
        execute(conn,"""UPDATE work_item SET state='canceled',lease_token=NULL,lease_until=NULL
          WHERE payload->>'campaign_id'=:id AND kind IN ('preview','verify_attempt') AND state IN ('queued','leased')""",id=str(cid))
        execute(conn,"UPDATE attempt SET state='deferred',reason='campaign_canceled' WHERE campaign_id=:id AND state IN ('planned','verifying')",id=cid)
    elif act=="close":
        if state!="active":
            conflict("invalid_transition","Only an active campaign can close.")
        from services.api import snapshots
        snapshots.capture(conn,p,row,body,config,closing=True)
        new="closed"
    else: conflict("invalid_transition","Action is not allowed in the current campaign state.")
    execute(conn,"UPDATE campaign SET state=:state,revision=revision+1 WHERE campaign_id=:id",state=new,id=cid)
    audit(conn,p,"campaign."+act,{"campaign_id":str(cid),"reason":body["reason"],"revision":row["revision"]+1})
    return campaigns._detail(campaigns._campaign(conn,cid),whole_scope=True,can_edit=False)

def authorize_read(conn,p,cid,repo):
    campaigns.visible_summary(conn,p,cid)
    row=campaigns._campaign(conn,cid)
    for source_repo in (repo, row["seed_repo_id"]):
        if not p.has_access(source_repo) or not repository(conn, source_repo)["available"]:
            raise not_found()
    target=execute(conn,"SELECT * FROM target WHERE campaign_id=:id AND repo_id=:repo",id=cid,repo=repo).mappings().one_or_none()
    if target is None: raise not_found()
    return row,target

def authorize_metadata(conn,p,cid,repo):
    # Review-granted target-only maintainers can see attempt metadata, not seed
    # source or artifact contents. Existing artifact checks remain unchanged.
    if p.has_access(repo,"review") and p.role in ("maintainer","admin","campaign_owner"):
        campaigns.visible_summary(conn,p,cid)
        row=campaigns._campaign(conn,cid)
        if not repository(conn,repo)["available"] or not repository(conn,row["seed_repo_id"])["available"]:raise not_found()
        target=execute(conn,"SELECT * FROM target WHERE campaign_id=:id AND repo_id=:repo",id=cid,repo=repo).mappings().one_or_none()
        if target is None:raise not_found()
        return row,target
    return authorize_read(conn,p,cid,repo)

def with_pr(conn,cid,repo,row):
    item=clean(row)
    pr=execute(conn,"""SELECT pr_id,state,publication_branch,published_sha,pr_number,current_head_sha,merge_sha
        FROM pull_request WHERE campaign_id=:id AND repo_id=:repo AND attempt_no=:n ORDER BY created_at DESC LIMIT 1""",id=cid,repo=repo,n=item["attempt"]).mappings().one_or_none()
    if pr:
        item["pull_request"]=clean(pr)
        blocked=execute(conn,"SELECT blocked_reason FROM fixture_publication_intent WHERE pr_id=:pr",pr=pr["pr_id"]).scalar_one_or_none()
        if blocked:item["publication_blocked_reason"]=blocked
        observation = execute(
            conn,
            """SELECT checks, recorded_at FROM fixture_pr_observation
               WHERE pr_id=:pr ORDER BY provider_revision DESC LIMIT 1""",
            pr=pr["pr_id"],
        ).mappings().one_or_none()
        if observation is not None and observation["checks"] is not None:
            item["current_pr_verifications"] = [
                clean({
                    "head_sha": pr["current_head_sha"],
                    "checked_sha": check["checked_sha"],
                    "check_context": check["context"],
                    "validation_manifest": check["manifest"],
                    "result": check["result"],
                    "recorded_at": observation["recorded_at"],
                })
                for check in observation["checks"]
            ]
    history=execute(conn,"""SELECT decision_id,outcome,reason,expected_head_sha,recorded_at FROM review_decision
        WHERE campaign_id=:id AND repo_id=:repo AND attempt_no=:n ORDER BY recorded_at DESC,decision_id DESC LIMIT 20""",id=cid,repo=repo,n=item["attempt"]).mappings().all()
    if history:item["review_history"]=[clean(x) for x in history]
    return item

def read(conn,p,cid,repo,n):
    authorize_metadata(conn,p,cid,repo)
    row=execute(conn,f"SELECT {FIELDS} FROM attempt WHERE campaign_id=:id AND repo_id=:repo AND attempt_no=:n",id=cid,repo=repo,n=n).mappings().one_or_none()
    if row is None:raise not_found()
    return with_pr(conn,cid,repo,row)

def listing(conn,p,cid,repo,page,limit):
    authorize_metadata(conn,p,cid,repo)
    rows=execute(conn,f"SELECT {FIELDS} FROM attempt WHERE campaign_id=:id AND repo_id=:repo AND attempt_no<:after ORDER BY attempt_no DESC LIMIT :size",id=cid,repo=repo,after=page.position or 2147483648,size=limit+1).mappings()
    return page.result([with_pr(conn,cid,repo,x) for x in rows],limit,lambda x:x["attempt"])

def authorize_retry(conn,p,cid,repo,n):
    row,target=authorize_read(conn,p,cid,repo)
    campaigns._require_campaign_role(p)
    if not p.has_access(repo,"manage"):raise forbidden()
    # Lock campaign, then attempt in the same order as the worker.
    row=campaigns._campaign(conn,cid,lock=True)
    attempt=execute(conn,"SELECT * FROM attempt WHERE campaign_id=:id AND repo_id=:repo AND attempt_no=:n FOR UPDATE",id=cid,repo=repo,n=n).mappings().one_or_none()
    if not attempt:raise not_found()
    return row,target,attempt

def retry(conn,p,authorized,body,config,request_id):
    row,target,a=authorized
    if row["state"]!="active" or not a["is_current"] or a["state"] not in ("failed","needs_review","deferred","declined"):
        conflict("retry_unavailable","Retry requires a current failed, deferred or review-required attempt in an active campaign.")
    if not repository(conn,target["repo_id"])["available"] or not repository(conn,row["seed_repo_id"])["available"]:
        conflict("repository_disabled","Source repository disabled.")
    if execute(conn,"SELECT 1 FROM pull_request WHERE campaign_id=:cid AND repo_id=:repo AND state IN ('publishing','open','merged')",cid=row["campaign_id"],repo=target["repo_id"]).first():
        conflict("publication_reserved","Wait for provider-confirmed closure before replacing a draft.")
    if a["base_sha"]!=target["indexed_sha"]:
        conflict("base_changed","A fresh verification of the moved base is required; the local runner cannot reuse the old preview.")
    approvals(conn,row)
    manifest=load_preview(config,row)
    execute(conn,"UPDATE attempt SET state='superseded',is_current=false WHERE campaign_id=:id AND repo_id=:repo AND attempt_no=:n",id=row["campaign_id"],repo=target["repo_id"],n=a["attempt_no"])
    allocate(conn,p,row,target,manifest,config,a["attempt_no"]+1)
    audit(conn,p,"attempt.retried",{"campaign_id":str(row["campaign_id"]),"repo_id":target["repo_id"],"attempt":a["attempt_no"]+1,"reason":body["reason"]})
    return {"request_id":request_id,"status":"queued"}

def artifact(conn,p,cid,repo,n,kind,key=None):
    authorize_read(conn,p,cid,repo)
    read(conn,p,cid,repo,n)
    value=execute(conn,"""SELECT digest FROM attempt_artifact WHERE campaign_id=:id AND repo_id=:repo AND attempt_no=:n AND kind=:kind
      AND (CAST(:key AS text) IS NULL OR digest::text=:key) ORDER BY recorded_at DESC,digest DESC LIMIT 1""",id=cid,repo=repo,n=n,kind=kind,key=key).scalar_one_or_none()
    if not value:raise not_found()
    return value
