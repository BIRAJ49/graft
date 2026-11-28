"""Independent directory leases for routed cells and their writer epochs."""

from contextlib import contextmanager, nullcontext
from functools import cache
from os import environ

from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError

from domain.commands import Problem
from services.api.config import postgres_url
from services.api.database import execute


def restrict_role(conn):
    allowed = execute(conn, """
        SELECT NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication)
          AND pg_has_role(current_user,CAST(:role AS name),'MEMBER')
          AND NOT pg_has_role(current_user,n.nspowner,'MEMBER')
          AND NOT pg_has_role(current_user,d.datdba,'MEMBER')
          AND NOT pg_has_role(current_user,'graft_directory_operator','MEMBER')
        FROM pg_roles r CROSS JOIN pg_namespace n CROSS JOIN pg_database d
        WHERE r.rolname=current_user AND n.nspname='graft_directory' AND d.datname=current_database()
    """, role="graft_directory_guard").scalar_one_or_none()
    if not allowed:
        raise Problem(503, "directory_role_unavailable", "Use a dedicated directory guard identity.")
    conn.exec_driver_sql("SET LOCAL ROLE graft_directory_guard")


class Directory:
    def __init__(self, url, cell):
        if bool(url) != bool(cell):
            raise ValueError("Configure both the directory guard URL and cell ID")
        self.cell = cell
        self.engine = create_engine(postgres_url(url), pool_pre_ping=True) if url else None

    @classmethod
    def from_env(cls):
        return cls(environ.get("GRAFT_DIRECTORY_GUARD_DATABASE_URL", ""), environ.get("GRAFT_CELL_ID", ""))

    def close(self):
        if self.engine is not None:
            self.engine.dispose()

    def guard(self, tenant, epoch=None):
        return self._guard(tenant, epoch) if self.engine is not None else nullcontext()

    @contextmanager
    def _guard(self, tenant, epoch):
        try:
            with self.engine.begin() as conn:
                restrict_role(conn)
                current = execute(conn, """
                    SELECT graft_directory.lock_active_cell(:t,:cell,CAST(:epoch AS bigint))
                """, t=tenant, cell=self.cell, epoch=epoch).scalar_one()
                if current is None:
                    raise Problem(409, "cell_fenced", "The tenant is unavailable in this cell.")
                yield current
        except DBAPIError as error:
            # Keep database internals and routing credentials outside HTTP responses.
            raise Problem(503, "cell_unavailable", "The tenant cell is temporarily unavailable.") from error


@cache
def worker_directory():
    return Directory.from_env()
