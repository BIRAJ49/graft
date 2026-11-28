"""Week 4 browser identity and GitHub integration routes."""
import hmac,time
from datetime import UTC,datetime,timedelta
from typing import Annotated,Literal
from urllib.parse import urlencode
from uuid import UUID
from fastapi import APIRouter,Request,Query
from fastapi.responses import JSONResponse,RedirectResponse,HTMLResponse
from cryptography.hazmat.primitives.asymmetric import rsa
from domain.commands import Problem,not_found
from services.api import identity,github_integration
from services.api.database import execute
from services.api.session import COOKIE_NAME,SESSION_TTL
from services.api.fixtures import DEV_IDENTITIES,FIXTURE_ISSUER
from adapters import oidc,github

def routes(_claims,_command,Payload,_development_origin):
    router=APIRouter()
    def cfg(r): return r.app.state.config
    def db(r): return r.app.state.db
    def tokens(r): return r.app.state.tokens
    def origin(r):
        if cfg(r).identity_mode=="development":
            _development_origin(r)
            return str(r.base_url).rstrip("/")
        return cfg(r).public_origin.rstrip("/")
    def browser(r,write=False):
        if cfg(r).identity_mode=="disabled": raise Problem(401,"unauthenticated","Sign in to continue.")
        if cfg(r).identity_mode=="development": _development_origin(r,write=write)
        sid=identity.sid_from(tokens(r),r.cookies.get(COOKIE_NAME))
        row=identity.session_row(db(r),sid,cfg(r).identity_mode)
        if write and not hmac.compare_digest(r.headers.get("X-CSRF-Token","").encode(),row["csrf"].encode()):
            raise Problem(403,"csrf_failed","A valid session CSRF token is required.")
        return row
    def binding(row): return row["sid"]+":"+str(row["generation"])+":"+str(row["tenant_id"])
    def cookie(r,response,token):
        response.set_cookie(COOKIE_NAME,token,max_age=SESSION_TTL,httponly=True,secure=cfg(r).identity_mode=="oidc" or r.url.scheme=="https",samesite="lax")
        return response
    @router.get("/v1/auth/login")
    def login(r:Request):
        mode=cfg(r).identity_mode
        if mode=="disabled": raise not_found()
        base=origin(r); b=identity.random(); verifier=identity.random()+identity.random(); nonce=identity.random()
        state=identity.flow(db(r),"oidc",b,{"verifier":verifier,"nonce":nonce})
        args={"response_type":"code","client_id":cfg(r).oidc_client_id if mode=="oidc" else "graft-recorded",
              "redirect_uri":base+"/v1/auth/callback","scope":"openid","state":state,"nonce":nonce,
              "code_challenge":oidc.challenge(verifier),"code_challenge_method":"S256","max_age":"900"}
        target=cfg(r).oidc_authorize_url if mode=="oidc" else base+"/dev/oidc/authorize"
        response=RedirectResponse(target+("&" if "?" in target else "?")+urlencode(args),303)
        response.set_cookie("graft_login",b,max_age=600,httponly=True,secure=mode=="oidc" or r.url.scheme=="https",samesite="lax")
        return response
    @router.get("/dev/oidc/authorize")
    def recorded_authorize(r:Request,state:str,nonce:str,code_challenge:str,fixture:str|None=None):
        if cfg(r).identity_mode!="development": raise not_found()
        _development_origin(r)
        b=r.cookies.get("graft_login","")
        with identity.auth_tx(db(r)) as c:
            flow=execute(c,"SELECT data FROM graft_internal.browser_flow WHERE state=:state AND binding=:b AND kind='oidc' AND expires_at>:now",state=state,b=b,now=identity.now()).scalar_one_or_none()
        if not flow or flow["nonce"]!=nonce or oidc.challenge(flow["verifier"])!=code_challenge: raise not_found()
        if fixture is None:
            import html
            links="".join('<li><a href="?'+html.escape(urlencode({"state":state,"nonce":nonce,"code_challenge":code_challenge,"fixture":f}))+'">'+f+'</a></li>' for f in DEV_IDENTITIES)
            return HTMLResponse("<!doctype html><html lang='en'><title>Recorded identity provider</title><h1>Choose a development identity</h1><ul>"+links+"</ul></html>")
        if fixture not in DEV_IDENTITIES: raise not_found()
        code=tokens(r).issue("recorded-code",{"state":state,"nonce":nonce,"challenge":code_challenge,"subject":DEV_IDENTITIES[fixture][1]},120)
        return RedirectResponse("/v1/auth/callback?"+urlencode({"state":state,"code":code}),303)
    @router.get("/v1/auth/callback")
    def callback(r:Request,state:Annotated[str,Query(min_length=1,max_length=512)],code:Annotated[str|None,Query(max_length=4096)]=None,error:Annotated[str|None,Query(max_length=512)]=None,error_description:Annotated[str|None,Query(max_length=512)]=None):
        if cfg(r).identity_mode=="disabled": raise not_found()
        origin(r)
        data=identity.consume(db(r),"oidc",state,r.cookies.get("graft_login",""))
        if bool(code)==bool(error): raise Problem(400,"invalid_callback","Exactly one code or error is required.")
        if error:
            result=RedirectResponse("/?login=denied",303);result.delete_cookie("graft_login");return result
        mode=cfg(r).identity_mode
        authenticated_at=None
        try:
            if mode=="development":
                c=tokens(r).open("recorded-code",code)
                if c["state"]!=state or c["nonce"]!=data["nonce"] or c["challenge"]!=oidc.challenge(data["verifier"]): raise ValueError()
                key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
                issuer=FIXTURE_ISSUER; audience="graft-recorded"; t=int(time.time())
                jwt=oidc.sign({"iss":issuer,"aud":audience,"sub":c["subject"],"nonce":data["nonce"],"iat":t,"exp":t+120},key)
                subject=oidc.verify(jwt,oidc.jwks(key),issuer,audience,data["nonce"])
            else:
                issuer=cfg(r).oidc_issuer;subject,authenticated_at=oidc.exchange(cfg(r),code,data["verifier"],data["nonce"])
        except Exception:
            raise Problem(401,"identity_verification_failed","Identity verification failed.") from None
        options=identity.choices(db(r),cfg(r),{"issuer":issuer,"subject":subject})
        if not options: raise Problem(403,"membership_required","No authorized organization.")
        old=None
        try: old=identity.sid_from(tokens(r),r.cookies.get(COOKIE_NAME))
        except Problem: pass
        token=identity.create_session(db(r),tokens(r),issuer,subject,None,mode,old,authenticated_at)
        result=cookie(r,RedirectResponse("/?select_tenant=1",303),token)
        result.delete_cookie("graft_login")
        return result
    @router.get("/v1/session/tenants")
    def tenants(r:Request):
        row=browser(r); result={"csrf_token":row["csrf"],"tenants":identity.choices(db(r),cfg(r),row)}
        if row["tenant_id"]: result["active_tenant_id"]=str(row["tenant_id"])
        return result
    @router.post("/v1/session/tenant")
    def select(r:Request,payload:Payload):
        from services.api.contracts import validate_request
        row=browser(r,True);validate_request("TenantSelection",payload)
        claim=identity.select(db(r),cfg(r),row,UUID(payload["tenant_id"]))
        with db(r).transaction(claim) as (_,p): return p.to_session()
    @router.post("/v1/auth/logout")
    def logout(r:Request):
        row=browser(r,True)
        with identity.auth_tx(db(r)) as c:
            execute(c,"DELETE FROM graft_internal.browser_session WHERE sid=:sid AND generation=:gen",sid=row["sid"],gen=row["generation"])
        result=JSONResponse({"request_id":r.state.request_id,"status":"accepted"});result.delete_cookie(COOKIE_NAME);return result
    @router.get("/v1/members")
    def members(r:Request,cursor:str|None=None,limit:Annotated[int,Query(ge=1,le=100)]=50):
        with db(r).transaction(_claims(r)) as (c,p):
            p.require_admin()
            page=tokens(r).page(p,"listMembers",{},cursor)
            rows=execute(c,"""SELECT issuer,subject,role,encode(sha256(convert_to(jsonb_build_array(issuer,subject)::text,'UTF8')),'hex') AS pos FROM membership
              WHERE encode(sha256(convert_to(jsonb_build_array(issuer,subject)::text,'UTF8')),'hex')>:after ORDER BY pos LIMIT :limit""",after=page.position or "",limit=limit+1).mappings()
            out=page.result([dict(x) for x in rows],limit,lambda x:x["pos"])
            for x in out["items"]: x.pop("pos")
            return out
    @router.get("/v1/installations")
    def installations(r:Request,cursor:str|None=None,limit:Annotated[int,Query(ge=1,le=100)]=50):
        with db(r).transaction(_claims(r)) as (c,p):
            p.require_admin()
            page=tokens(r).page(p,"listInstallations",{},cursor)
            rows=execute(c,"SELECT installation_id,account_id,enabled FROM installation WHERE installation_id>:after ORDER BY installation_id LIMIT :limit",after=page.position or 0,limit=limit+1).mappings()
            return page.result([dict(x) for x in rows],limit,lambda x:x["installation_id"])
    @router.post("/v1/integrations/github/connect",status_code=201)
    def connect(r:Request,payload:Payload):
        if cfg(r).github_mode=="disabled": raise Problem(503,"provider_unavailable","GitHub is not configured.")
        def run(c,p,_):
            row=browser(r); state=identity.random()
            execute(c,"INSERT INTO graft_internal.browser_flow VALUES (:state,'github',:binding,CAST(:data AS jsonb),:exp)",state=state,binding=binding(row),data='{"return_path":"/settings/integrations"}',exp=identity.now()+600)
            base=origin(r)
            target=base+"/dev/github/install" if cfg(r).github_mode=="recorded" else "https://github.com/apps/"+cfg(r).github_app_slug+"/installations/new"
            return {"install_url":target+"?"+urlencode({"state":state}),"expires_at":(datetime.now(UTC)+timedelta(minutes=10)).isoformat()}
        return _command(r,"Connect",payload,"/v1/integrations/github/connect",201,lambda c,p:p.require_admin(recent=True),run)
    @router.get("/dev/github/install")
    def recorded_install(r:Request,state:str):
        if cfg(r).github_mode!="recorded": raise not_found()
        row=browser(r);claim=identity.claims(row)
        with db(r).transaction(claim) as (_,p): p.require_admin(recent=True)
        import html
        links=[]
        for i in (101,201,301,401):
            v=github.recorded_installation(i)
            if github.owner(cfg(r),v["account_id"])==row["tenant_id"]:
                links.append('<li><a href="/v1/integrations/github/callback?'+html.escape(urlencode({"state":state,"installation_id":i,"setup_action":"install"}))+'">Install '+str(i)+'</a></li>')
        links.append('<li><a href="/v1/integrations/github/callback?'+html.escape(urlencode({"state":state,"setup_action":"request"}))+'">Request approval</a></li>')
        return HTMLResponse("<!doctype html><html lang='en'><title>Recorded GitHub App</title><h1>Recorded GitHub App installation</h1><ul>"+"".join(links)+"</ul></html>")
    @router.get("/v1/integrations/github/callback")
    def complete(r:Request,state:Annotated[str,Query(min_length=1,max_length=512)],installation_id:Annotated[int|None,Query(ge=1,le=9007199254740991)]=None,setup_action:Literal["install","update","request"]|None=None):
        row=browser(r);claim=identity.claims(row)
        with db(r).transaction(claim) as (_,p): p.require_admin(recent=True)
        identity.consume(db(r),"github",state,binding(row))
        if setup_action=="request": return RedirectResponse("/settings/integrations?status=pending",303)
        if not installation_id: raise Problem(422,"invalid_installation","Installation identity required.")
        try: verified=github.installation(cfg(r),installation_id)
        except Problem: raise
        except Exception: raise Problem(503,"provider_unavailable","Provider inventory verification failed.") from None
        with db(r).transaction(claim,write=True) as (c,p):
            p.require_admin(recent=True); github_integration.enroll(c,p,cfg(r),verified)
        e=github_integration.engine(cfg(r))
        try: github_integration.verify_role(e);github_integration.promote(e,installation_id,r.app.state.db.directory)
        finally: e.dispose()
        return RedirectResponse("/settings/integrations?status=connected",303)
    @router.post("/v1/integrations/github/events",status_code=202)
    async def events(r:Request):
        d=r.headers.get("X-GitHub-Delivery",""); event=r.headers.get("X-GitHub-Event","")
        if not d or not event or len(d)>512 or len(event)>512: raise Problem(400,"invalid_delivery","Delivery and event headers are required.")
        raw=bytearray()
        async for chunk in r.stream():
            if len(raw)+len(chunk)>1024*1024: raise Problem(413,"body_too_large","Webhook too large.")
            raw.extend(chunk)
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(github_integration.receive,cfg(r),bytes(raw),r.headers.get("X-Hub-Signature-256"),d,event,r.app.state.db.directory)
    return router
