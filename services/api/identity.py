"""Durable browser authentication, without granting cross-tenant membership reads."""
import json
import secrets
import time
from contextlib import contextmanager
from uuid import UUID
from domain.commands import Problem,not_found
from services.api.database import execute,json_value
from services.api.session import Claims,SESSION_TTL
from services.api.fixtures import PRIMARY_TENANT,OTHER_TENANT
from adapters.oidc import challenge

def now(): return int(time.time())
def random(): return secrets.token_urlsafe(32)

@contextmanager
def auth_tx(db):
    with db.engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL ROLE graft_command")
        yield conn

def create_session(db,tokens,issuer,subject,tenant,mode,old_sid=None,authenticated_at=None):
    sid=random(); csrf=random(); t=now()
    with auth_tx(db) as conn:
        execute(conn,"DELETE FROM graft_internal.browser_session WHERE expires_at<=:t",t=t)
        if old_sid: execute(conn,"DELETE FROM graft_internal.browser_session WHERE sid=:sid",sid=old_sid)
        execute(conn,"""INSERT INTO graft_internal.browser_session(sid,issuer,subject,tenant_id,csrf,authenticated_at,expires_at,mode)
            VALUES (:sid,:issuer,:subject,:tenant,:csrf,:t,:exp,:mode)""",sid=sid,issuer=issuer,subject=subject,tenant=tenant,csrf=csrf,t=authenticated_at if authenticated_at is not None else t,exp=t+SESSION_TTL,mode=mode)
    return tokens.issue("browser",{"sid":sid},SESSION_TTL)

def session_row(db,sid,mode):
    with auth_tx(db) as conn:
        row=execute(conn,"SELECT * FROM graft_internal.browser_session WHERE sid=:sid AND expires_at>:t AND mode=:mode",sid=sid,t=now(),mode=mode).mappings().one_or_none()
    if not row: raise Problem(401,"unauthenticated","Sign in to continue.")
    return dict(row)

def sid_from(tokens,cookie):
    try:
        if not cookie or len(cookie)>4096: raise ValueError()
        return tokens.open("browser",cookie)["sid"]
    except (ValueError,KeyError,TypeError):
        raise Problem(401,"unauthenticated","Sign in to continue.") from None

def claims(row):
    if not row["tenant_id"]: raise Problem(409,"tenant_required","Select an organization.")
    return Claims(tenant_id=row["tenant_id"],issuer=row["issuer"],subject=row["subject"],csrf_token=row["csrf"],issued_at=row["authenticated_at"],session_id=row["sid"],generation=row["generation"])

def choices(db,config,row):
    tenants=config.identity_tenants or ([PRIMARY_TENANT,OTHER_TENANT] if config.environment=="development" else [])
    result=[]
    for tenant in tenants:
        with db.engine.begin() as c:
            c.exec_driver_sql("SET LOCAL ROLE graft_reader")
            execute(c,"SELECT set_config('graft.tenant_id',:tenant,true)",tenant=str(tenant))
            item=execute(c,"""SELECT t.tenant_id,t.name FROM graft.tenant t JOIN graft.membership m USING(tenant_id)
                WHERE m.issuer=:issuer AND m.subject=:subject""",issuer=row["issuer"],subject=row["subject"]).mappings().one_or_none()
            if item: result.append({"tenant_id":str(item["tenant_id"]),"name":item["name"]})
    return result

def select(db,config,row,tenant):
    if str(tenant) not in {x["tenant_id"] for x in choices(db,config,row)}: raise not_found()
    with auth_tx(db) as conn:
        changed=execute(conn,"""UPDATE graft_internal.browser_session SET tenant_id=:tenant,csrf=:csrf,generation=generation+1
          WHERE sid=:sid AND generation=:gen AND expires_at>:t RETURNING *""",tenant=tenant,csrf=random(),sid=row["sid"],gen=row["generation"],t=now()).mappings().one_or_none()
    if not changed: raise Problem(409,"session_changed","Refresh the session.")
    return claims(changed)

def flow(db,kind,binding,data):
    state=random()
    with auth_tx(db) as c:
        execute(c,"DELETE FROM graft_internal.browser_flow WHERE expires_at<=:t",t=now())
        execute(c,"INSERT INTO graft_internal.browser_flow VALUES (:state,:kind,:binding,CAST(:data AS jsonb),:exp)",state=state,kind=kind,binding=binding,data=json_value(data),exp=now()+600)
    return state

def consume(db,kind,state,binding):
    with auth_tx(db) as c:
        data=execute(c,"DELETE FROM graft_internal.browser_flow WHERE state=:state AND kind=:kind AND binding=:binding AND expires_at>:t RETURNING data",state=state,kind=kind,binding=binding,t=now()).scalar_one_or_none()
    if data is None: raise Problem(409,"invalid_state","The flow is expired, already used or belongs to another session.")
    return data
