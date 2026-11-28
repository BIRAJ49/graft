"""Drain durable rollout projection work with a dedicated projector login."""

import argparse
import os
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine

from services.api.config import postgres_url
from services.api.database import execute
from services.api.directory import worker_directory
from services.worker.assessment import assess_build


def verify_projector(engine):
    with engine.connect() as conn:
        allowed = execute(conn, """
            SELECT NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication)
               AND pg_has_role(current_user,'graft_projector','MEMBER')
               AND NOT pg_has_role(current_user,n.nspowner,'MEMBER')
               AND NOT pg_has_role(current_user,d.datdba,'MEMBER')
               AND NOT pg_has_role(current_user,'graft_command','MEMBER')
               AND NOT pg_has_role(current_user,'graft_worker','MEMBER')
               AND NOT pg_has_role(current_user,'graft_publisher','MEMBER')
            FROM pg_roles r CROSS JOIN pg_namespace n CROSS JOIN pg_database d
            WHERE r.rolname=current_user AND n.nspname='graft' AND d.datname=current_database()
        """).scalar_one_or_none()
        if not allowed:
            raise ValueError("Use a dedicated limited Graft projector login")


def begin_projection(conn, tenant):
    conn.exec_driver_sql("SET LOCAL ROLE graft_projector")
    conn.exec_driver_sql("SET LOCAL search_path TO graft,pg_catalog,pg_temp")
    execute(conn, "SELECT set_config('graft.tenant_id',:tenant,true)", tenant=str(tenant))


def project_scope(conn, payload):
    workload = UUID(payload["workload_id"]) if payload.get("workload_id") else None
    repo = payload.get("repo_id")
    if workload is None and (type(repo) is not int or repo <= 0):
        raise ValueError("Projection jobs require a scoped workload or repository")
    execute(conn, """
        SELECT project_workload_evidence(t.campaign_id,t.repo_id,t.workload_id)
        FROM target_workload t JOIN campaign_scope USING (tenant_id,campaign_id)
        WHERE (CAST(:workload AS uuid) IS NULL OR t.workload_id=:workload)
          AND (CAST(:repo AS bigint) IS NULL OR t.repo_id=:repo)
        ORDER BY t.campaign_id,t.repo_id,t.workload_id
    """, workload=workload, repo=repo).all()


def drain(engine, tenant, limit=100, recorded_root=None):
    verify_projector(engine)
    processed = 0
    for _ in range(limit):
        with worker_directory().guard(tenant), engine.begin() as conn:
            begin_projection(conn, tenant)
            job = execute(conn, """
                SELECT job_id,kind,payload FROM work_item
                WHERE job_class='evidence' AND (kind='project_workload' OR (:fixture AND kind='assess_build'))
                  AND state='queued' AND available_at<=now()
                ORDER BY priority DESC,available_at,job_id LIMIT 1 FOR UPDATE SKIP LOCKED
            """, fixture=recorded_root is not None).mappings().one_or_none()
            if job is None:
                break
            try:
                if job["kind"] == "assess_build":
                    assess_build(conn, recorded_root, job["payload"]["repo_id"], job["payload"]["attestation_ref"])
                project_scope(conn, job["payload"])
            except (ValueError, TypeError, KeyError):
                execute(conn, "UPDATE work_item SET state='dead',last_error_code='invalid_scope' WHERE job_id=:id",
                        id=job["job_id"])
                continue
            execute(conn, "UPDATE work_item SET state='done' WHERE job_id=:id", id=job["job_id"])
            processed += 1
    with worker_directory().guard(tenant), engine.begin() as conn:
        begin_projection(conn, tenant)
        execute(conn, "SELECT reopen_unresolved_campaigns(:limit)", limit=limit)
    return processed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True, type=UUID)
    parser.add_argument("--limit", type=int, choices=range(1, 1001), default=100, metavar="1..1000")
    parser.add_argument("--recorded-root", type=Path)
    args = parser.parse_args()
    if args.recorded_root and (os.environ.get("GRAFT_ENVIRONMENT"), os.environ.get("GRAFT_GITHUB_MODE")) != ("development", "recorded"):
        parser.error("Recorded package assessment requires recorded development mode.")
    engine = create_engine(postgres_url(os.environ["GRAFT_PROJECTOR_DATABASE_URL"]))
    try:
        print({"projected_jobs": drain(engine, args.tenant, args.limit, args.recorded_root)})
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
