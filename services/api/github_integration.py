"""Verified installation enrollment and durable signed webhook receipts."""
import hashlib,hmac,json
from contextlib import contextmanager
from datetime import UTC,datetime,timedelta
from uuid import uuid4
from sqlalchemy import create_engine
from domain.commands import Problem,not_found
from services.api.database import execute,json_value,audit
from services.api.config import postgres_url
from adapters import github

def enroll(conn,p,config,verified):
    i,a=verified["installation_id"],verified["account_id"]
    if github.owner(config,a)!=p.tenant_id: raise not_found()
    existing=execute(conn,"SELECT tenant_id,account_id FROM graft_internal.installation_route WHERE installation_id=:i",i=i).mappings().one_or_none()
    if existing and (existing["tenant_id"]!=p.tenant_id or existing["account_id"]!=a): raise not_found()
    # Global installation uniqueness also rejects another tenant's historical binding.
    result=execute(conn,"""INSERT INTO installation(tenant_id,installation_id,account_id)
      VALUES (:t,:i,:a) ON CONFLICT (installation_id) DO NOTHING RETURNING 1""",t=p.tenant_id,i=i,a=a).scalar_one_or_none()
    if not result:
        row=execute(conn,"SELECT account_id FROM installation WHERE installation_id=:i",i=i).scalar_one_or_none()
        if row!=a: raise not_found()
        execute(conn,"UPDATE installation SET enabled=true WHERE installation_id=:i",i=i)
    execute(conn,"INSERT INTO graft_internal.installation_route VALUES (:i,:t,:a) ON CONFLICT DO NOTHING",i=i,t=p.tenant_id,a=a)
    ids=[r["repo_id"] for r in verified["repositories"]]
    execute(conn,"UPDATE repository SET enabled=false WHERE installation_id=:i AND NOT(repo_id=ANY(CAST(:ids AS bigint[])))",i=i,ids=ids)
    for r in verified["repositories"]:
        # Do not silently migrate an existing repo to a different installation.
        execute(conn,"""INSERT INTO repository(tenant_id,repo_id,installation_id,full_name,owner_team,default_branch)
          VALUES (:t,:repo_id,:i,:full_name,'unassigned',:default_branch)
          ON CONFLICT (tenant_id,repo_id) DO UPDATE SET full_name=excluded.full_name,default_branch=excluded.default_branch,enabled=true
          WHERE repository.installation_id=excluded.installation_id""",t=p.tenant_id,i=i,**r)
    audit(conn,p,"github.installation_verified",{"installation_id":i,"account_id":a})
    return i

def engine(config):
    if config.github_mode=="disabled": raise Problem(503,"provider_unavailable","GitHub is not configured.")
    return create_engine(postgres_url(config.github_ingress_database_url.get_secret_value()))

def verify_role(e):
    with e.connect() as c:
        ok=execute(c,"""SELECT NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
         AND pg_has_role(current_user,'graft_quarantine','MEMBER') AND pg_has_role(current_user,'graft_ingress','MEMBER')
         AND NOT pg_has_role(current_user,'graft_command','MEMBER') AND NOT pg_has_role(current_user,'graft_worker','MEMBER')
         AND NOT pg_has_role(current_user,'graft_approver','MEMBER') AND NOT pg_has_role(current_user,(SELECT nspowner FROM pg_namespace WHERE nspname='graft'),'MEMBER')
         FROM pg_roles WHERE rolname=current_user""").scalar_one()
        if not ok: raise RuntimeError("Use a limited dedicated ingress login")

def validate_event(event,body):
    if not isinstance(body,dict): raise Problem(422,"invalid_event","Invalid provider envelope.")
    i=body.get("installation",{}).get("id") if isinstance(body.get("installation"),dict) else None
    if type(i) is not int or not 0<i<=9007199254740991: raise Problem(422,"invalid_event","Installation identity required.")
    if event in ("installation","installation_repositories","repository"):
        if not isinstance(body.get("action"),str): raise Problem(422,"invalid_event","Action required.")
        if event=="repository" and (not isinstance(body.get("repository"),dict) or type(body["repository"].get("id")) is not int):
            raise Problem(422,"invalid_event","Repository identity required.")
        if event=="installation_repositories":
            removed=body.get("repositories_removed",[])
            if not isinstance(removed,list) or any(not isinstance(r,dict) or type(r.get("id")) is not int for r in removed):
                raise Problem(422,"invalid_event","Invalid removed repositories.")
    if event in ("pull_request","check_run","check_suite","merge_group"):
        repo=body.get("repository")
        if not isinstance(repo,dict) or type(repo.get("id")) is not int or not 0<repo["id"]<=9007199254740991:
            raise Problem(422,"invalid_event","Repository identity required.")
    return i

@contextmanager
def routed_delivery(engine, installation, directory):
    if directory is not None and directory.engine is not None:
        with engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL ROLE graft_quarantine")
            tenant = execute(conn, """
                SELECT tenant_id FROM graft_internal.installation_route WHERE installation_id=:id
            """, id=installation).scalar_one_or_none()
        if tenant is not None:
            with directory.guard(tenant):
                yield True
            return
    yield False


def promote(e,i,directory=None):
    """Atomic receipt+outbox transfer; unknown installations remain quarantined."""
    with routed_delivery(e,i,directory), e.begin() as c:
        c.exec_driver_sql("SET LOCAL ROLE graft_quarantine")
        route=execute(c,"SELECT * FROM graft_internal.installation_route WHERE installation_id=:i",i=i).mappings().one_or_none()
        if not route: return
        rows=execute(c,"""SELECT * FROM graft_internal.inbound_quarantine WHERE installation_id=:i AND promoted_at IS NULL
          AND received_at>now()-interval '7 days' ORDER BY received_at,delivery_id FOR UPDATE""",i=i).mappings().all()
        for r in rows:
            c.exec_driver_sql("SET LOCAL ROLE graft_ingress")
            c.exec_driver_sql("SET LOCAL search_path TO graft,pg_catalog")
            execute(c,"SELECT set_config('graft.tenant_id',:t,true)",t=str(route["tenant_id"]))
            verified=execute(c,"SELECT account_id FROM installation WHERE installation_id=:i",i=i).scalar_one_or_none()
            if verified!=route["account_id"]: raise RuntimeError("Installation routing mismatch")
            inserted=execute(c,"""INSERT INTO inbound_event(tenant_id,source,delivery_id,payload_digest,payload_ref)
              VALUES (:t,'github',:d,:digest,:ref) ON CONFLICT DO NOTHING RETURNING 1""",t=route["tenant_id"],d=r["delivery_id"],digest=r["payload_digest"],ref=r["payload_ref"]).scalar_one_or_none()
            if inserted:
                body=json.loads(bytes(r["raw_body"])); event=r["event_name"]; action=body.get("action")
                # Fail closed immediately on revocation. Re-enablement requires verified inventory enrollment.
                if event=="installation" and action in ("deleted","suspend"):
                    execute(c,"UPDATE installation SET enabled=false WHERE installation_id=:i",i=i)
                    execute(c,"UPDATE repository SET enabled=false WHERE installation_id=:i",i=i)
                removed=[]
                if event=="installation_repositories": removed=[x["id"] for x in body.get("repositories_removed",[])]
                if event=="repository" and action in ("transferred","deleted","archived"): removed=[body["repository"]["id"]]
                if removed: execute(c,"UPDATE repository SET enabled=false WHERE installation_id=:i AND repo_id=ANY(CAST(:ids AS bigint[]))",i=i,ids=removed)
                execute(c,"""INSERT INTO work_item(tenant_id,job_id,operation_key,kind,job_class,payload,state)
                    VALUES (:t,:job,:key,'github_reconcile','evidence',CAST(:payload AS jsonb),'queued') ON CONFLICT DO NOTHING""",
                    t=route["tenant_id"],job=uuid4(),key="github:"+r["delivery_id"],payload=json_value({"installation_id":i,"delivery_id":r["delivery_id"],"event":event,"digest":r["payload_digest"]}))
                if event in ("pull_request","check_run","check_suite","merge_group"):
                    repo=body["repository"]["id"]
                    if execute(c,"SELECT 1 FROM repository WHERE repo_id=:repo AND installation_id=:i",repo=repo,i=i).first():
                        execute(c,"""INSERT INTO work_item(tenant_id,job_id,operation_key,kind,job_class,payload,state,priority,deadline_at)
                          VALUES (:t,:job,:key,'github_pr_reconcile','publication',CAST(:payload AS jsonb),'queued',20,now()+interval '1 day') ON CONFLICT DO NOTHING""",
                          t=route["tenant_id"],job=uuid4(),key="github-pr:"+r["delivery_id"],payload=json_value({"installation_id":i,"repo_id":repo,"delivery_id":r["delivery_id"],"event":event,"pr_number":body.get("number") if event=="pull_request" and type(body.get("number")) is int and 0<body["number"]<=9007199254740991 else None}))
            c.exec_driver_sql("SET LOCAL ROLE graft_quarantine")
            execute(c,"UPDATE graft_internal.inbound_quarantine SET promoted_at=now() WHERE delivery_id=:d",d=r["delivery_id"])

def receive(config,raw,signature,delivery,event,directory=None):
    expected="sha256="+hmac.new(config.github_webhook_secret.get_secret_value().encode(),raw,hashlib.sha256).hexdigest()
    if config.github_mode=="disabled" or not hmac.compare_digest((signature or "").encode(),expected.encode()): raise Problem(401,"invalid_signature","Invalid webhook signature.")
    try:
        from services.api.app import _unique_keys,_nonfinite
        body=json.loads(raw,object_pairs_hook=_unique_keys,parse_constant=_nonfinite)
    except (ValueError,UnicodeError): raise Problem(400,"invalid_json","Invalid webhook body.") from None
    i=validate_event(event,body); key="sha256:"+hashlib.sha256(raw).hexdigest()
    e=engine(config)
    try:
        verify_role(e)
        with routed_delivery(e,i,directory) as guarded:
            with e.begin() as c:
                c.exec_driver_sql("SET LOCAL ROLE graft_quarantine")
                execute(c,"DELETE FROM graft_internal.inbound_quarantine WHERE promoted_at IS NULL AND received_at<=now()-interval '7 days'")
                execute(c,"""INSERT INTO graft_internal.inbound_quarantine(delivery_id,installation_id,payload_digest,payload_ref,event_name,raw_body)
                    VALUES (:d,:i,:key,:ref,:event,:body) ON CONFLICT DO NOTHING""",d=delivery,i=i,key=key,ref="quarantine:"+delivery,event=event,body=raw)
                row=execute(c,"SELECT installation_id,payload_digest,event_name FROM graft_internal.inbound_quarantine WHERE delivery_id=:d",d=delivery).mappings().one()
                if row["installation_id"]!=i or row["payload_digest"]!=key or row["event_name"]!=event: raise Problem(409,"delivery_conflict","Delivery identity was reused with different content.")
            promote(e,i,None if guarded else directory)
    finally: e.dispose()
    return {"delivery_id":delivery}
