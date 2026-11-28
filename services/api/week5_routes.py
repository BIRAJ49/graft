"""Week 5 attempt and release catalog HTTP surface."""
from datetime import UTC,datetime,timedelta
from typing import Annotated,Literal
from uuid import UUID
from fastapi import APIRouter,Request,Path,Query
from fastapi.responses import JSONResponse,Response
from domain.commands import digest,not_found
from services.api import workflow,bundles,preview_artifacts
from services.api.contracts import validate_request

RepoId=Annotated[int,Path(ge=1,le=9007199254740991)]
AttemptNo=Annotated[int,Path(ge=1,le=2147483647)]
Cursor=Annotated[str|None,Query(max_length=512)]
Limit=Annotated[int,Query(ge=1,le=100)]

def routes(_claims,_command,Payload,_idempotency_key):
    r=APIRouter()
    @r.get("/v1/campaigns/{id}/targets/{repo}/attempts")
    def list_attempts(request: Request,id:UUID,repo:RepoId,cursor:Cursor=None,limit:Limit=50):
        with request.app.state.db.transaction(_claims(request)) as (c,p):
            page=request.app.state.tokens.page(p,"listAttempts",{"id":str(id),"repo":repo},cursor)
            return workflow.listing(c,p,id,repo,page,limit)

    @r.get("/v1/campaigns/{id}/targets/{repo}/attempts/{attempt}")
    def read_attempt(request:Request,id:UUID,repo:RepoId,attempt:AttemptNo):
        with request.app.state.db.transaction(_claims(request)) as (c,p):
            return workflow.read(c,p,id,repo,attempt)

    @r.post("/v1/campaigns/{id}/targets/{repo}/attempts/{attempt}/retry",status_code=202)
    def retry_attempt(request:Request,id:UUID,repo:RepoId,attempt:AttemptNo,payload:Payload):
        return _command(request,"Reason",payload,f"/v1/campaigns/{id}/targets/{repo}/attempts/{attempt}/retry",202,
            lambda c,p:workflow.authorize_retry(c,p,id,repo,attempt),
            lambda c,p,a:workflow.retry(c,p,a,payload,request.app.state.config,request.state.request_id))

    @r.get("/v1/campaigns/{id}/targets/{repo}/attempts/{attempt}/artifacts/{kind}")
    def attempt_artifact(request:Request,id:UUID,repo:RepoId,attempt:AttemptNo,
        kind:Literal["diff","validation","plan","seed_index","target_index","base_comparison","failure_report"],
        digest:Annotated[str|None,Query(pattern="^sha256:[0-9a-f]{64}$")]=None):
        from domain.commands import digest as hash_value
        with request.app.state.db.transaction(_claims(request)) as (c,p):
            key=workflow.artifact(c,p,id,repo,attempt,kind,digest)
            token=request.app.state.tokens.issue("attempt-download",dict(actor=p.actor,tenant=str(p.tenant_id),
               session=hash_value(p.claims.csrf_token),campaign=str(id),repo=repo,attempt=attempt,kind=kind,digest=key),300)
        preview_artifacts.read_content(request.app.state.config,key)
        return {"digest":key,"download_url":str(request.url_for("download_attempt_artifact",token=token)),
                "expires_at":(datetime.now(UTC)+timedelta(seconds=300)).isoformat()}

    @r.get("/dev/attempt-download/{token}")
    def download_attempt_artifact(request:Request,token:str):
        try:
            if len(token)>4096:raise ValueError()
            link=request.app.state.tokens.open("attempt-download",token)
        except (ValueError,KeyError,TypeError):raise not_found()
        with request.app.state.db.transaction(_claims(request)) as (c,p):
            if link["actor"]!=p.actor or link["tenant"]!=str(p.tenant_id) or link["session"]!=digest(p.claims.csrf_token):raise not_found()
            key=workflow.artifact(c,p,UUID(link["campaign"]),link["repo"],link["attempt"],link["kind"],link["digest"])
        return Response(preview_artifacts.read_content(request.app.state.config,key),media_type="application/json",
            headers={"Content-Disposition":'attachment; filename="'+key[7:]+'.json"'})

    @r.get("/v1/engine-bundles")
    def list_bundle_approvals(request:Request,cursor:Cursor=None,limit:Limit=50):
        with request.app.state.db.transaction(_claims(request)) as (c,p):
            return bundles.listing(c,p,request.app.state.tokens.page(p,"listBundleApprovals",{},cursor),limit)

    @r.post("/v1/engine-bundles",status_code=201)
    def approve_bundle(request:Request,payload:Payload):
        p=bundles.operator(request);key=_idempotency_key(request);validate_request("ApproveBundle",payload)
        with bundles.transaction(request.app.state.config,p,request.app.state.db.directory) as c:
            status,response=__import__("services.api.database",fromlist=["record_command"]).record_command(c,p,key,"POST","/v1/engine-bundles",payload,201,
                lambda:bundles.approve(c,p,request.app.state.config,payload))
        return JSONResponse(response,status_code=status)

    @r.post("/v1/engine-bundles/{purpose}/{digest}/withdrawal")
    def withdraw_bundle(request:Request,purpose:Literal["rule_baseline","ranker","evaluator"],digest:Annotated[str,Path(pattern="^sha256:[0-9a-f]{64}$")],payload:Payload):
        p=bundles.operator(request);idem=_idempotency_key(request);validate_request("WithdrawBundle",payload)
        from services.api.database import record_command
        with bundles.transaction(request.app.state.config,p,request.app.state.db.directory) as c:
            status,response=record_command(c,p,idem,"POST",f"/v1/engine-bundles/{purpose}/{digest}/withdrawal",payload,200,
                lambda:bundles.withdraw(c,p,purpose,digest,payload))
        return JSONResponse(response,status_code=status)
    from services.api import reviews

    @r.post("/v1/campaigns/{id}/targets/{repo}/decisions",status_code=201)
    def record_decision(request:Request,id:UUID,repo:RepoId,payload:Payload):
        return _command(request,"Decision",payload,f"/v1/campaigns/{id}/targets/{repo}/decisions",201,
            lambda c,p:reviews.authorize(c,p,id,repo,payload["attempt"]),
            lambda c,p,a:reviews.record(c,p,a,payload,request.app.state.config))

    @r.get("/v1/campaigns/{id}/targets/{repo}/attempts/{attempt}/pr-verifications")
    def list_pr_verifications(request:Request,id:UUID,repo:RepoId,attempt:AttemptNo,cursor:Cursor=None,limit:Limit=50):
        with request.app.state.db.transaction(_claims(request)) as (c,p):
            page=request.app.state.tokens.page(p,"listPrHeadVerifications",{"id":str(id),"repo":repo,"attempt":attempt},cursor)
            return reviews.history(c,p,id,repo,attempt,page,limit)
    return r
