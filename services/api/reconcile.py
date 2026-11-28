"""Bounded GitHub reconciliation command using only the dedicated ingress login."""
import argparse
from uuid import uuid4
from domain.commands import Problem
from services.api.config import Config
from services.api.database import execute
from services.api.directory import Directory
from services.api.github_integration import engine,verify_role,promote
from adapters import github

def scope(conn,tenant):
    conn.exec_driver_sql("SET LOCAL ROLE graft_ingress")
    conn.exec_driver_sql("SET LOCAL search_path TO graft,pg_catalog")
    execute(conn,"SELECT set_config('graft.tenant_id',:t,true)",t=str(tenant))

def reconcile_one(e,config,tenant,installation):
    token=uuid4()
    with e.begin() as c:
        scope(c,tenant)
        job=execute(c,"""SELECT job_id,tries FROM work_item WHERE kind='github_reconcile'
            AND payload->>'installation_id'=:i
            AND ((state='queued' AND available_at<=now()) OR (state='leased' AND lease_until<=now()))
            ORDER BY available_at,job_id LIMIT 1 FOR UPDATE SKIP LOCKED""",i=str(installation)).mappings().one_or_none()
        if not job:return False
        if job["tries"]>=6:
            execute(c,"UPDATE work_item SET state='dead',lease_token=NULL,lease_until=NULL,last_error_code='retry_exhausted' WHERE job_id=:id",id=job["job_id"])
            return True
        execute(c,"UPDATE work_item SET state='leased',lease_token=:token,lease_until=now()+interval '2 minutes',tries=tries+1 WHERE job_id=:id",token=token,id=job["job_id"])
        active=execute(c,"SELECT enabled FROM installation WHERE installation_id=:i",i=installation).scalar_one()
    try:
        verified=github.installation(config,installation) if active else None
        with e.begin() as c:
            scope(c,tenant)
            valid=execute(c,"SELECT 1 FROM work_item WHERE job_id=:id AND state='leased' AND lease_token=:token AND lease_until>now() FOR UPDATE",id=job["job_id"],token=token).scalar_one_or_none()
            if not valid:return True
            row=execute(c,"SELECT account_id,enabled FROM installation WHERE installation_id=:i FOR UPDATE",i=installation).mappings().one()
            if verified and row["enabled"]:
                if row["account_id"]!=verified["account_id"] or github.owner(config,row["account_id"])!=tenant:
                    raise ValueError("Installation ownership mismatch")
                ids=[r["repo_id"] for r in verified["repositories"]]
                execute(c,"UPDATE repository SET enabled=false WHERE installation_id=:i AND NOT(repo_id=ANY(CAST(:ids AS bigint[])))",i=installation,ids=ids)
                for r in verified["repositories"]:
                    # Never restore revoked access on an out-of-order event. Explicit re-enrollment required.
                    execute(c,"""INSERT INTO repository(tenant_id,repo_id,installation_id,full_name,owner_team,default_branch)
                      VALUES (:t,:repo_id,:i,:full_name,'unassigned',:default_branch)
                      ON CONFLICT (tenant_id,repo_id) DO UPDATE SET full_name=excluded.full_name,default_branch=excluded.default_branch
                      WHERE repository.installation_id=excluded.installation_id""",t=tenant,i=installation,**r)
            execute(c,"UPDATE work_item SET state='done',lease_token=NULL,lease_until=NULL,last_error_code=NULL WHERE job_id=:id AND lease_token=:token",id=job["job_id"],token=token)
    except Exception:
        with e.begin() as c:
            scope(c,tenant)
            execute(c,"""UPDATE work_item SET state=CASE WHEN tries>=6 THEN 'dead' ELSE 'queued' END,lease_token=NULL,lease_until=NULL,
              available_at=now()+make_interval(secs=>LEAST(300,2^tries)::int),last_error_code='provider_reconcile_failed'
              WHERE job_id=:id AND lease_token=:token""",id=job["job_id"],token=token)
        raise
    return True

def drain(config,limit=100):
    e=engine(config)
    directory=Directory(config.directory_guard_database_url.get_secret_value(),config.cell_id)
    try:
        verify_role(e)
        with e.begin() as c:
            c.exec_driver_sql("SET LOCAL ROLE graft_quarantine")
            execute(c,"DELETE FROM graft_internal.inbound_quarantine WHERE promoted_at IS NULL AND received_at<=now()-interval '7 days'")
            routes=execute(c,"SELECT installation_id,tenant_id FROM graft_internal.installation_route ORDER BY installation_id").mappings().all()
        count=0
        for route in routes:
            i=route["installation_id"]; tenant=route["tenant_id"]
            try:
                promote(e,i,directory)
                while count<limit:
                    with directory.guard(tenant):
                        if not reconcile_one(e,config,tenant,i):
                            break
                    count+=1
            except Problem as error:
                if error.code!="cell_fenced":
                    raise
            if count>=limit:break
        return count
    finally:
        directory.close()
        e.dispose()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--limit",type=int,default=100)
    a=p.parse_args()
    if not 1<=a.limit<=1000:p.error("Limit must be 1–1000")
    print({"reconciled":drain(Config.from_env(),a.limit)})

if __name__=="__main__":main()
