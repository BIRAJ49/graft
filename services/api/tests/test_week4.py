"""Recorded enterprise identity, GitHub callbacks and ingress against real PostgreSQL."""
import hashlib,hmac,json,os,time
from types import SimpleNamespace
from urllib.parse import urlsplit,parse_qs
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from cryptography.hazmat.primitives.asymmetric import rsa
from adapters import oidc,github
from services.api.app import create_app
from services.api.fixtures import PRIMARY_TENANT,OTHER_TENANT
from services.api.session import COOKIE_NAME
from services.api.tests.helpers import _expect,_login
from services.api.database import execute
from services.api.config import postgres_url
from sqlalchemy import create_engine

SECRET="recorded-fixture-webhook-not-production"
def callback_url(url,**params):
    from urllib.parse import urlencode
    state=parse_qs(urlsplit(url).query)["state"][0]
    return "/v1/integrations/github/callback?"+urlencode({"state":state,**params})

@pytest.fixture
def integrated(config):
    url=os.environ.get("GRAFT_GITHUB_INGRESS_DATABASE_URL")
    if not url: pytest.skip("Requires limited ingress role")
    return config.model_copy(update={"github_mode":"recorded","github_ingress_database_url":type(config.database_url)(url),"github_webhook_secret":type(config.database_url)(SECRET)})

def oidc_login(client,fixture):
    a=client.get("/v1/auth/login",follow_redirects=False)
    assert a.status_code==303
    assert parse_qs(urlsplit(a.headers["location"]).query)["code_challenge_method"]==["S256"]
    b=client.get(a.headers["location"]+"&fixture="+fixture,follow_redirects=False)
    assert b.status_code==303
    c=client.get(b.headers["location"],follow_redirects=False)
    assert c.status_code==303
    assert client.get(b.headers["location"],follow_redirects=False).status_code==409
    return _expect(client.get("/v1/session/tenants"),200,"TenantChoices")

def switch(client,choices,tenant):
    return _expect(client.post("/v1/session/tenant",json={"tenant_id":str(tenant)},headers={"X-CSRF-Token":choices["csrf_token"]}),200,"Session")

def test_oidc_session_switch_logout(config):
    with TestClient(create_app(config)) as c:
        choices=oidc_login(c,"shared-admin")
        assert {x["tenant_id"] for x in choices["tenants"]}=={str(PRIMARY_TENANT),str(OTHER_TENANT)}
        assert c.get("/v1/session").status_code==409
        old_cookie=c.cookies.get(COOKIE_NAME)
        a=switch(c,choices,PRIMARY_TENANT)
        assert c.cookies.get(COOKIE_NAME)==old_cookie
        assert a["csrf_token"]!=choices["csrf_token"]
        assert {x["installation_id"] for x in _expect(c.get("/v1/installations"),200,"InstallationPage")["items"]} >= {101}
        choices=_expect(c.get("/v1/session/tenants"),200,"TenantChoices")
        b=switch(c,choices,OTHER_TENANT)
        assert b["csrf_token"]!=a["csrf_token"]
        assert all(x["account_id"]==201 for x in _expect(c.get("/v1/installations"),200,"InstallationPage")["items"])
        _expect(c.post("/v1/session/tenant",json={"tenant_id":str(PRIMARY_TENANT)},headers={"X-CSRF-Token":a["csrf_token"]}),403)
        _expect(c.post("/v1/auth/logout",headers={"X-CSRF-Token":b["csrf_token"]}),200,"OutcomeReceipt")
        c.cookies.set(COOKIE_NAME,old_cookie)
        _expect(c.get("/v1/session"),401)

def test_oidc_error_consumes_state(config):
    with TestClient(create_app(config)) as c:
        a=c.get("/v1/auth/login",follow_redirects=False)
        state=parse_qs(urlsplit(a.headers["location"]).query)["state"][0]
        url="/v1/auth/callback?state="+state+"&error=access_denied"
        assert c.get(url,follow_redirects=False).status_code==303
        assert c.get(url,follow_redirects=False).status_code==409

def test_id_token_checks():
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    t=int(time.time()); claims={"iss":"https://id.example","aud":"client","nonce":"n","sub":"user","iat":t,"exp":t+60}
    jwks=oidc.jwks(key)
    assert oidc.verify(oidc.sign(claims,key),jwks,"https://id.example","client","n",t)=="user"
    for changes in ({"iss":"https://other"},{"aud":"wrong"},{"nonce":"wrong"},{"exp":t-1},{"aud":["client","other"]}):
        with pytest.raises(ValueError): oidc.verify(oidc.sign({**claims,**changes},key),jwks,"https://id.example","client","n",t)
    with pytest.raises(Exception): oidc.verify(oidc.sign(claims,rsa.generate_private_key(public_exponent=65537,key_size=2048)),jwks,"https://id.example","client","n",t)
    assert oidc.verify(oidc.sign({**claims,"auth_time":t-60},key),jwks,"https://id.example","client","n",t,True)==("user",t-60)
    with pytest.raises(ValueError): oidc.verify(oidc.sign({**claims,"auth_time":t-901},key),jwks,"https://id.example","client","n",t,True)
    with pytest.raises(ValueError,match="Non-public endpoint"): oidc.http_json("https://127.0.0.1/")

def test_install_and_webhook(integrated,monkeypatch):
    primary_id=1000000+uuid4().int%100000000
    other_id=primary_id+100000001
    original=github.recorded_installation
    def recorded(i):
        if i in (primary_id,other_id):
            return {"installation_id":i,"account_id":101 if i==primary_id else 201,
                    "repositories":[{"repo_id":i,"full_name":"recorded/fixture-"+str(i),"default_branch":"main"}]}
        return original(i)
    monkeypatch.setattr(github,"recorded_installation",recorded)
    with TestClient(create_app(integrated)) as c:
        headers=_login(c,"shared-admin")
        def connect(headers=headers):
            return _expect(c.post("/v1/integrations/github/connect",json={"return_path":"/settings/integrations"},headers={**headers,"Idempotency-Key":str(uuid4())}),201,"InstallLink")["install_url"]
        def event(i,action="created",name="installation",delivery=None,signature=True,**extra):
            raw=json.dumps({"installation":{"id":i},"action":action,**extra},separators=(",",":")).encode()
            d=delivery or str(uuid4())
            h="sha256="+hmac.new(SECRET.encode(),raw,hashlib.sha256).hexdigest()
            return c.post("/v1/integrations/github/events",content=raw,headers={"X-GitHub-Delivery":d,"X-GitHub-Event":name,"X-Hub-Signature-256":h if signature else "wrong"}),d
        r,d=event(primary_id,signature=False);_expect(r,401)
        r,d=event(primary_id);_expect(r,202,"Delivery")
        e=create_engine(postgres_url(integrated.github_ingress_database_url.get_secret_value()))
        try:
            with e.begin() as conn:
                conn.exec_driver_sql("SET LOCAL ROLE graft_quarantine")
                assert execute(conn,"SELECT promoted_at FROM graft_internal.inbound_quarantine WHERE delivery_id=:d",d=d).scalar_one() is None
            pending=callback_url(connect(),setup_action="request")
            r=c.get(pending,follow_redirects=False);assert r.status_code==303 and "pending" in r.headers["location"]
            assert c.get(pending,follow_redirects=False).status_code==409
            wrong=callback_url(connect(),installation_id=other_id,setup_action="install")
            _expect(c.get(wrong,follow_redirects=False),404)
            old=callback_url(connect(),installation_id=primary_id,setup_action="install")
            other=switch(c,c.get("/v1/session/tenants").json(),OTHER_TENANT)
            _expect(c.get(old,follow_redirects=False),409)
            other_link=callback_url(connect({"X-CSRF-Token":other["csrf_token"]}),installation_id=other_id,setup_action="install")
            assert c.get(other_link,follow_redirects=False).status_code==303
            primary=switch(c,c.get("/v1/session/tenants").json(),PRIMARY_TENANT)
            link=callback_url(connect({"X-CSRF-Token":primary["csrf_token"]}),installation_id=primary_id,setup_action="install")
            assert c.get(link,follow_redirects=False).status_code==303
            assert c.get(link,follow_redirects=False).status_code==409
            _expect(event(primary_id,delivery=d)[0],202)
            _expect(event(primary_id,action="deleted",delivery=d)[0],409)
            with e.begin() as conn:
                conn.exec_driver_sql("SET LOCAL ROLE graft_ingress")
                conn.exec_driver_sql("SET LOCAL search_path TO graft,pg_catalog")
                execute(conn,"SELECT set_config('graft.tenant_id',:t,true)",t=str(PRIMARY_TENANT))
                assert execute(conn,"SELECT count(*) FROM inbound_event WHERE delivery_id=:d",d=d).scalar_one()==1
            claims=c.app.state.tokens.authenticate(c.cookies.get(COOKIE_NAME))
            with c.app.state.db.transaction(claims,write=True) as (conn,p):
                assert execute(conn,"SELECT count(*) FROM work_item WHERE operation_key=:key",key="github:"+d).scalar_one()==1
            from services.api.reconcile import reconcile_one
            assert reconcile_one(e,integrated,PRIMARY_TENANT,primary_id)
            # Use new fixture repo, leaving Billing/Orders intact for prior tests.
            grant={"issuer":primary["issuer"],"subject":primary["subject"],"level":"manage","reason":"test connector"}
            _expect(c.put(f"/v1/repositories/{primary_id}/grants",json=grant,headers={"X-CSRF-Token":primary["csrf_token"],"Idempotency-Key":str(uuid4())}),200)
            from services.api.source_broker import source_record
            with c.app.state.db.transaction(claims) as (conn,p):
                assert source_record(conn,p,primary_id)["available"]
            _expect(event(primary_id,"transferred","repository",repository={"id":primary_id})[0],202)
            _expect(c.get(f"/v1/repositories/{primary_id}/pull-requests/7/seed"),409)
            assert not next(x for x in c.get("/v1/repositories").json()["items"] if x["repo_id"]==primary_id)["enabled"]
            _expect(event(primary_id,"deleted")[0],202)
            assert not next(x for x in c.get("/v1/installations").json()["items"] if x["installation_id"]==primary_id)["enabled"]
            from services.api.reconcile import reconcile_one
            while reconcile_one(e,integrated,PRIMARY_TENANT,primary_id): pass
            with c.app.state.db.transaction(claims,write=True) as (conn,p):
                assert execute(conn,"SELECT state FROM work_item WHERE operation_key=:key",key="github:"+d).scalar_one()=="done"
        finally: e.dispose()

def test_recorded_source_tree():
    config=SimpleNamespace(environment="development",github_mode="recorded")
    row={"tenant_id":PRIMARY_TENANT,"installation_id":101,"repo_id":101}
    candidate=github.seed(config,row,7)
    a=github.snapshot(config,row,candidate["seed_before"]);b=github.snapshot(config,row,candidate["seed_after"])
    assert a["sha"]!=b["sha"] and a["archive_digest"]!=b["archive_digest"]
    assert github.snapshot(config,row,a["sha"])["archive_digest"]==a["archive_digest"]


def test_live_inventory_requires_unique_complete_provider_pages(monkeypatch):
    config = SimpleNamespace(github_mode="live", github_app_id=3)
    monkeypatch.setattr(github, "app_jwt", lambda _: "fixture")
    monkeypatch.setattr(github, "token", lambda *_: "fixture")

    def repository(repo_id):
        return {"id": repo_id, "owner": {"id": 10}, "full_name": f"example/repo-{repo_id}", "default_branch": "main"}

    first = [repository(repo_id) for repo_id in range(1, 101)]
    last_page = {"total_count": 101, "repositories": [repository(100)]}

    def api(path, _):
        if path == "/app/installations/7":
            return {"id": 7, "app_id": 3, "account": {"id": 10}, "target_type": "Organization"}
        if path.endswith("page=1"):
            return {"total_count": 101, "repositories": first}
        assert path.endswith("page=2")
        return last_page

    monkeypatch.setattr(github, "api", api)
    with pytest.raises(ValueError, match="identity mismatch"):
        github.installation(config, 7)
    last_page["total_count"] = 100
    with pytest.raises(ValueError, match="changed during pagination"):
        github.installation(config, 7)
    last_page.update(total_count=101, repositories=[repository(101)])
    assert len(github.installation(config, 7)["repositories"]) == 101


def test_live_snapshot_refuses_mismatched_pinned_commit_or_tree(monkeypatch):
    config = SimpleNamespace(environment="production", github_mode="live")
    prefix = "/repos/example/orders"
    monkeypatch.setattr(github, "safe_repo", lambda *_: (prefix, "fixture"))
    commit, tree = "a" * 40, "b" * 40
    response = {"sha": "c" * 40, "commit": {"tree": {"sha": tree}}}
    calls = []

    def api(path, _):
        calls.append(path)
        if path == f"{prefix}/commits/{commit}":
            return response
        assert path == f"{prefix}/git/trees/{tree}?recursive=1"
        return {"sha": "d" * 40, "tree": []}

    monkeypatch.setattr(github, "api", api)
    with pytest.raises(ValueError, match="Pinned commit identity mismatch"):
        github.snapshot(config, {"repo_id": 7}, commit)
    assert calls == [f"{prefix}/commits/{commit}"]
    response["sha"] = commit
    with pytest.raises(ValueError, match="mismatched source tree"):
        github.snapshot(config, {"repo_id": 7}, commit)
