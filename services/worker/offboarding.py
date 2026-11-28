"""Fence a durable offboarding request in the independent directory."""

import argparse
import os
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import create_engine

from services.api.config import postgres_url
from services.api.database import execute
from services.api.reporting import EvidenceDatabase


def fence(cell_db, directory, tenant, cell, backup_days):
    auth = SimpleNamespace(tenant_id=tenant)
    with cell_db.transaction(auth) as conn:
        request = execute(conn, "SELECT request_id,directory_epoch FROM offboarding_request").mappings().one_or_none()
    if request is None:
        raise ValueError("No authorized offboarding request exists for this tenant")
    if request["directory_epoch"] is not None:
        return request["directory_epoch"]

    # The directory commit precedes the cell receipt. Retrying the same request
    # after a lost response returns the same tombstone and epoch.
    with directory.begin() as conn:
        allowed = execute(conn, """
            SELECT NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication)
              AND pg_has_role(current_user,'graft_directory_operator','MEMBER')
              AND NOT pg_has_role(current_user,n.nspowner,'MEMBER')
              AND NOT pg_has_role(current_user,d.datdba,'MEMBER')
            FROM pg_roles r CROSS JOIN pg_namespace n CROSS JOIN pg_database d
            WHERE r.rolname=current_user AND n.nspname='graft_directory' AND d.datname=current_database()
        """).scalar_one_or_none()
        if not allowed:
            raise ValueError("Use a dedicated limited directory operator login")
        conn.exec_driver_sql("SET LOCAL ROLE graft_directory_operator")
        epoch = execute(conn, """
            SELECT graft_directory.fence_for_offboarding(:t,:cell,:request,:days)
        """, t=tenant, cell=cell, request=request["request_id"], days=backup_days).scalar_one()
        if epoch is None:
            raise ValueError("The directory route or tombstone does not permit this request")
    with cell_db.transaction(auth) as conn:
        execute(conn, """
            UPDATE offboarding_request SET directory_epoch=:epoch,fenced_at=now()
            WHERE request_id=:id AND directory_epoch IS NULL
        """, epoch=epoch, id=request["request_id"])
    return epoch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", type=UUID, required=True)
    parser.add_argument("--backup-days", type=int, choices=range(1, 366), required=True, metavar="1..365")
    args = parser.parse_args()
    cell = EvidenceDatabase("graft_offboarder", os.environ["GRAFT_OFFBOARDER_DATABASE_URL"])
    directory = create_engine(postgres_url(os.environ["GRAFT_DIRECTORY_OPERATOR_DATABASE_URL"]))
    try:
        print({"fenced_epoch": fence(cell, directory, args.tenant, os.environ["GRAFT_CELL_ID"], args.backup_days)})
    finally:
        directory.dispose()
        cell.close()


if __name__ == "__main__":
    main()
