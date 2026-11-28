"""Tenant-bound units of work, repository authorization and command receipts."""

import json
from contextlib import contextmanager, nullcontext
from uuid import uuid4

from sqlalchemy import create_engine, text

from domain.commands import Problem, digest, not_found
from services.api.config import postgres_url
from services.api.session import Principal


def execute(conn, sql, **values):
    return conn.execute(text(sql), values)


def json_value(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def principal_for(conn, claims):
    role = execute(
        conn,
        "SELECT role FROM membership WHERE issuer=:issuer AND subject=:subject",
        issuer=claims.issuer,
        subject=claims.subject,
    ).scalar_one_or_none()
    if role is None:
        raise Problem(401, "unauthenticated", "The session membership is unavailable.")
    grants = execute(
        conn,
        "SELECT repo_id, level FROM repo_grant WHERE issuer=:issuer AND subject=:subject ORDER BY repo_id",
        issuer=claims.issuer,
        subject=claims.subject,
    )
    return Principal(claims, role, dict(grants.tuples().all()))


class Database:
    def __init__(self, config, directory=None):
        self.directory = directory
        self.engine = create_engine(
            postgres_url(config.database_url.get_secret_value()), pool_pre_ping=True
        )

    def verify_runtime_role(self):
        with self.engine.connect() as conn:
            permitted = execute(
                conn,
                """
                SELECT NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication)
                       AND NOT pg_has_role(current_user,n.nspowner,'MEMBER')
                       AND NOT pg_has_role(current_user,d.datdba,'MEMBER')
                       AND pg_has_role(current_user,'graft_command','MEMBER')
                       AND NOT pg_has_role(current_user,'graft_worker','MEMBER')
                       AND NOT pg_has_role(current_user,'graft_approver','MEMBER')
                FROM pg_roles r CROSS JOIN pg_namespace n CROSS JOIN pg_database d
                WHERE r.rolname=current_user AND n.nspname='graft' AND d.datname=current_database()
                """,
            ).scalar_one_or_none()
            if not permitted:
                raise RuntimeError(
                    "Connect the API with a dedicated Graft runtime role after migrations"
                )

    @contextmanager
    def transaction(self, claims, *, write=False):
        fence = self.directory.guard(claims.tenant_id) if self.directory is not None else nullcontext()
        with fence, self.engine.begin() as conn:
            if not write:
                conn.exec_driver_sql(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                )
            conn.exec_driver_sql(
                "SET LOCAL ROLE graft_command"
                if write
                else "SET LOCAL ROLE graft_reader"
            )
            conn.exec_driver_sql("SET LOCAL search_path TO graft, pg_catalog, pg_temp")
            conn.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
            execute(
                conn,
                "SELECT set_config('graft.tenant_id', :tenant_id, true)",
                tenant_id=str(claims.tenant_id),
            )
            if write:
                # Serialize this milestone's control-plane writes per tenant.
                execute(conn, "SELECT tenant_id FROM tenant FOR UPDATE")
            if claims.session_id:
                # Lock the server-side generation for commands; prevent a switched session from writing to its previous tenant.
                if write:
                    active=execute(conn,"""SELECT 1 FROM graft_internal.browser_session WHERE sid=:sid AND generation=:gen
                        AND tenant_id=:tenant AND expires_at>extract(epoch FROM now()) FOR SHARE""",
                        sid=claims.session_id,gen=claims.generation,tenant=claims.tenant_id).scalar_one_or_none()
                    if not active:
                        raise Problem(409,"session_changed","Refresh the session.")
            yield conn, principal_for(conn, claims)


def repository(conn, repo_id):
    row = (
        execute(
            conn,
            """
        SELECT r.*, r.enabled AND i.enabled AS available
        FROM repository r JOIN installation i USING (tenant_id,installation_id)
        WHERE r.repo_id=:repo_id
        """,
            repo_id=repo_id,
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_found()
    return row


def audit(conn, principal, action, resource):
    execute(
        conn,
        """
        INSERT INTO audit_event (tenant_id,event_id,actor,action,resource)
        VALUES (:tenant_id,:event_id,:actor,:action,CAST(:resource AS jsonb))
        """,
        tenant_id=principal.tenant_id,
        event_id=uuid4(),
        actor=principal.actor,
        action=action,
        resource=json_value(resource),
    )


def record_command(conn, principal, key, method, route, payload, status, apply):
    request_digest = digest([method, route, str(principal.tenant_id), payload])
    previous = (
        execute(
            conn,
            """
        SELECT request_digest,status_code,response FROM command_receipt
        WHERE actor=:actor AND idempotency_key=:key
        """,
            actor=principal.actor,
            key=key,
        )
        .mappings()
        .one_or_none()
    )
    if previous is not None:
        if previous["request_digest"] != request_digest:
            raise Problem(
                409,
                "idempotency_conflict",
                "The key was already used for a different command.",
            )
        return previous["status_code"], previous["response"]

    response = apply()
    execute(
        conn,
        """
        INSERT INTO command_receipt (tenant_id,actor,idempotency_key,request_digest,method,route,status_code,response)
        VALUES (:tenant_id,:actor,:key,:request_digest,:method,:route,:status,CAST(:response AS jsonb))
        """,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        key=key,
        request_digest=request_digest,
        method=method,
        route=route,
        status=status,
        response=json_value(response),
    )
    return status, response
