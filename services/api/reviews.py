"""Head-bound maintainer decisions; GitHub remains authoritative for merges."""
from uuid import uuid4,UUID
from domain.commands import forbidden,not_found,Problem
from services.api import workflow
from services.api.database import execute,json_value,audit
from services.worker.replay import store
from adapters.recorded_publication import RecordedProvider,Conflict

def authorize(c,p,cid,repo,n):
    workflow.authorize_metadata(c,p,cid,repo)
    if p.role not in ("maintainer","admin","campaign_owner") or not p.has_access(repo,"review"):
        raise forbidden()
    a=execute(c,"SELECT * FROM attempt WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n FOR UPDATE",cid=cid,repo=repo,n=n).mappings().one_or_none()
    if not a:raise not_found()
    return a

def record(c,p,a,body,config):
    cid,repo,n=a["campaign_id"],a["repo_id"],a["attempt_no"]
    if not a["is_current"]:raise Problem(409,"stale_attempt","Review the current attempt.")
    pr=execute(c,"SELECT * FROM pull_request WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n AND state IN ('publishing','open')",cid=cid,repo=repo,n=n).mappings().one_or_none()
    v=body.get("verification") or {}
    if pr:
        if pr["state"]!="open" or str(pr["pr_id"])!=body.get("pr_id") or pr["current_head_sha"]!=body.get("expected_head_sha"):
            raise Problem(409,"stale_head","Refresh the current open draft before reviewing.")
        if config.environment!="development" or not config.preview_evidence_directory:
            raise Problem(503,"provider_unavailable","Qualified provider reconciliation is unavailable.")
        try:
            provider=RecordedProvider(config.preview_evidence_directory,p.tenant_id,repo)
            status, ref, remote = provider.snapshot(pr["publication_branch"])
            if (
                not status["enabled"] or not ref or not remote or remote["state"] != "open"
                or remote["head"] != pr["current_head_sha"] or ref["head"] != remote["head"]
                or ref["intent"] != remote["intent"] or remote["intent"] != str(pr["pr_id"])
            ):
                raise ValueError()
            checks = execute(
                c,
                "SELECT checks FROM fixture_pr_observation WHERE pr_id=:id AND provider_revision=:rev",
                id=pr["pr_id"], rev=remote["revision"],
            ).scalar_one_or_none()
            if checks is None:
                raise ValueError()
        except (ValueError,KeyError,OSError,Conflict):
            raise Problem(409,"reconciliation_required","Provider state changed; reconcile before reviewing.") from None
        if v:
            match=next((x for x in checks if x["context"]==v["check_context"] and x["checked_sha"]==v["checked_sha"] and x["manifest"]==v["validation_manifest"]),None)
            if not match or (body["outcome"]=="accept" and match["result"]!="passed"):
                raise Problem(409,"verification_stale","Acceptance requires current passing head verification.")
        if body["outcome"]=="accept":
            if not v or any(x["result"]!="passed" for x in checks):
                raise Problem(409,"verification_stale","Required current checks have not passed.")
            campaign=workflow.campaigns._campaign(c,cid)
            workflow.approvals(c,campaign)
            if execute(c,"SELECT policy_digest FROM tenant").scalar_one()!=a["policy_digest"]:
                raise Problem(409,"stale_policy","Campaign policy changed; review requires current verification.")
    elif body.get("pr_id") or body["outcome"]=="accept":
        raise Problem(409,"stale_head","No current open draft matches this decision.")
    elif a["state"] not in ("ready","needs_review","failed","deferred"):
        raise Problem(409,"review_unavailable","Attempt is not ready for review.")
    key=uuid4()
    evidence={"evidence_ref":body["evidence_ref"]}
    row=execute(c,"""INSERT INTO review_decision(tenant_id,decision_id,campaign_id,repo_id,attempt_no,reviewer,outcome,reason,evidence,pr_id,expected_head_sha,verified_sha,verification_context,verification_manifest)
        VALUES (:t,:id,:cid,:repo,:n,:reviewer,:outcome,:reason,CAST(:evidence AS jsonb),:pr,:head,:checked,:context,:manifest)
        RETURNING decision_id,recorded_at""",t=p.tenant_id,id=key,cid=cid,repo=repo,n=n,reviewer=p.actor,outcome=body["outcome"],reason=body["reason"],evidence=json_value(evidence),pr=body.get("pr_id"),head=body.get("expected_head_sha"),checked=v.get("checked_sha"),context=v.get("check_context"),manifest=v.get("validation_manifest")).mappings().one()
    if body["outcome"] in ("reject", "defer", "edit"):
        # Never close or overwrite a provider draft on a Graft review decision.
        # The open reservation remains until the provider confirms closure.
        execute(c,"UPDATE attempt SET state=:state,reason=:reason WHERE campaign_id=:cid AND repo_id=:repo AND attempt_no=:n",state="declined" if body["outcome"]=="reject" else "deferred",reason="maintainer_"+body["outcome"],cid=cid,repo=repo,n=n)
    if pr and pr["current_head_sha"]!=pr["published_sha"] and execute(c,"SELECT (policy->>'training_consent')::boolean FROM tenant").scalar_one():
        from services.worker.publication import files
        old=files(config.preview_evidence_directory,provider.commit(pr["published_sha"]))
        new=files(config.preview_evidence_directory,provider.commit(pr["current_head_sha"]))
        changed=sorted(k for k in old.keys()|new.keys() if old.get(k)!=new.get(k))
        correction=store(config.preview_evidence_directory,{"environment":"synthetic-local","decision_id":str(key),"pr_id":str(pr["pr_id"]),"published_sha":pr["published_sha"],"reviewed_sha":pr["current_head_sha"],"outcome":body["outcome"],"changed_path_count":len(changed),"extensions":sorted({k.rsplit(".",1)[-1] for k in changed if "." in k}),"edit_plan":a["edit_plan"]})
        execute(c,"INSERT INTO fixture_correction(tenant_id,decision_id,manifest_digest) VALUES (:t,:id,:key)",t=p.tenant_id,id=key,key=correction)
    audit(c,p,"review.recorded",{"decision_id":str(key),"campaign_id":str(cid),"repo_id":repo,"attempt":n,"outcome":body["outcome"]})
    return workflow.clean(row)

def history(c,p,cid,repo,n,page,limit):
    workflow.read(c,p,cid,repo,n)
    # One stable PR per attempt; keyset cursor uses compact recorded timestamp and
    # manifest digest to avoid exceeding the signed cursor size limit.
    pos=page.position or ["1970-01-01T00:00:00+00:00",""]
    rows=execute(c,"""SELECT v.head_sha,v.checked_sha,v.check_context,v.validation_manifest,v.result,v.recorded_at
        FROM pr_head_verification v JOIN pull_request p USING(tenant_id,pr_id)
        WHERE p.campaign_id=:cid AND p.repo_id=:repo AND p.attempt_no=:n
        AND (v.recorded_at,v.validation_manifest::text)>(CAST(:ts AS timestamptz),:key)
        ORDER BY v.recorded_at,v.validation_manifest LIMIT :size""",cid=cid,repo=repo,n=n,ts=pos[0],key=pos[1],size=limit+1).mappings()
    return page.result([workflow.clean(r) for r in rows],limit,lambda x:[x["recorded_at"],x["validation_manifest"]])
