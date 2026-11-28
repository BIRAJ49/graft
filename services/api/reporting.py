"""Durable, generation-bound deployment observations and liveness receipts."""

from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import create_engine

from domain.commands import Problem, digest, not_found
from services.api import inventory
from services.api.config import postgres_url
from services.api.database import audit, execute, json_value


class EvidenceDatabase:
    def __init__(self, role, url, directory=None):
        self.role = role
        self.directory = directory
        self.engine = create_engine(postgres_url(url), pool_pre_ping=True) if url else None

    @contextmanager
    def transaction(self, identity):
        if self.engine is None:
            raise Problem(503, "evidence_ingest_unavailable", "Evidence ingestion is unavailable.")
        fence = self.directory.guard(identity.tenant_id) if self.directory is not None else nullcontext()
        with fence, self.engine.begin() as conn:
            permitted = execute(conn, """
                SELECT NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication)
                   AND pg_has_role(current_user, CAST(:role AS name), 'MEMBER')
                   AND NOT pg_has_role(current_user, n.nspowner, 'MEMBER')
                   AND NOT pg_has_role(current_user, d.datdba, 'MEMBER')
                   AND (SELECT count(*) FROM pg_roles x
                        WHERE x.rolname LIKE 'graft_%' AND x.rolname<>current_user
                          AND pg_has_role(current_user,x.oid,'MEMBER'))=1
                FROM pg_roles r CROSS JOIN pg_namespace n CROSS JOIN pg_database d
                WHERE r.rolname=current_user AND n.nspname='graft' AND d.datname=current_database()
            """, role=self.role).scalar_one_or_none()
            if not permitted:
                raise Problem(503, "evidence_ingest_unavailable", "A dedicated evidence identity is required.")
            # Role names are application constants, independent of the evidence token.
            conn.exec_driver_sql("SET LOCAL ROLE " + self.role)
            conn.exec_driver_sql("SET LOCAL search_path TO graft,pg_catalog,pg_temp")
            execute(conn, "SELECT set_config('graft.tenant_id',:tenant,true)", tenant=str(identity.tenant_id))
            yield conn

    def close(self):
        if self.engine is not None:
            self.engine.dispose()


def queue_projection(conn, tenant, job_key, **scope):
    execute(conn, """
        INSERT INTO work_item(tenant_id,job_id,operation_key,kind,job_class,priority,payload,state)
        VALUES (:tenant,:job,:key,'project_workload','evidence',50,CAST(:payload AS jsonb),'queued')
    """, tenant=tenant, job=uuid4(), key=job_key, payload=json_value(scope))


def record(conn, identity, workload_id, body, *, heartbeat=False, now=None):
    now = now or datetime.now(UTC)
    generation, revision = body["generation"], body["revision"]
    horizon = execute(conn, """
        SELECT lock_reporter_workload(:workload,:generation,:issuer,:subject)
    """, workload=workload_id, generation=generation, issuer=identity.issuer,
        subject=identity.subject).scalar_one()
    if horizon is None:
        raise not_found()

    observed = datetime.fromisoformat(body["observed_at"]).astimezone(UTC)
    if observed > now + timedelta(minutes=2):
        raise Problem(422, "future_observation", "Report an observation within the accepted clock skew.")

    keys = {"workload": workload_id, "generation": generation, "revision": revision}
    latest = execute(conn, """
        SELECT revision,observed_at,observability,active_set_digest
        FROM deployment_observation WHERE workload_id=:workload AND generation=:generation
        ORDER BY revision DESC LIMIT 1
    """, **keys).mappings().one_or_none()

    receipt = {"workload_id": str(workload_id), "generation": generation, "revision": revision, "replayed": False}
    if heartbeat:
        if (latest is None or latest["revision"] != revision or latest["observability"] != "complete"
            or latest["active_set_digest"] != body["active_set_digest"]):
            raise Problem(409, "stale_active_set", "Heartbeat requires the current complete active set.")
        if observed <= latest["observed_at"]:
            return 200, {**receipt, "replayed": True}
        advanced = execute(conn, """
            INSERT INTO workload_heartbeat(tenant_id,workload_id,generation,revision,active_set_digest,last_observed_at)
            VALUES (:tenant,:workload,:generation,:revision,:active_set,:observed)
            ON CONFLICT (tenant_id,workload_id,generation,revision) DO UPDATE
                SET last_observed_at=excluded.last_observed_at
                WHERE workload_heartbeat.last_observed_at<excluded.last_observed_at
        """, **keys, tenant=identity.tenant_id, active_set=body["active_set_digest"], observed=observed)
        return 200, {**receipt, "replayed": advanced.rowcount == 0}

    artifacts = sorted(body["active_artifact_digests"])
    body_digest = digest({**body, "active_artifact_digests": artifacts, "observed_at": observed.isoformat()})
    previous = execute(conn, """
        SELECT body_digest FROM deployment_observation
        WHERE workload_id=:workload AND generation=:generation AND revision=:revision
    """, **keys).scalar_one_or_none()
    if previous:
        if previous != body_digest:
            raise Problem(409, "report_revision_conflict", "This revision already holds different evidence.")
        return 200, {**receipt, "replayed": True}
    if observed < now - horizon or (latest and (revision <= latest["revision"] or observed < latest["observed_at"])):
        raise Problem(409, "stale_observation", "Report a fresh, newer observation for the current generation.")
    execute(conn, """
        INSERT INTO deployment_observation(tenant_id,workload_id,generation,revision,observed_at,
            artifact_digests,active_set_digest,body_digest,evidence_ref,observability)
        VALUES (:tenant,:workload,:generation,:revision,:observed,CAST(:artifacts AS sha256_digest[]),
            :active_set,:body_digest,:ref,:observability)
    """, **keys, tenant=identity.tenant_id, observed=observed, artifacts=artifacts,
        active_set=digest(artifacts), body_digest=body_digest, ref=body["evidence_ref"], observability=body["observability"])
    queue_projection(conn, identity.tenant_id, f"observation:{workload_id}:{generation}:{revision}", workload_id=str(workload_id))
    return 201, receipt


def handover(conn, principal, workload, body, config):
    if workload["state"] == "retired" or workload["generation"] != body["expected_generation"]:
        raise Problem(409, "stale_reporter_generation", "Refresh the current workload generation.")
    issuer = body["new_reporter_issuer"]
    if not any(item.issuer == issuer and item.tenant_id == principal.tenant_id for item in config.evidence_authorities):
        raise Problem(422, "reporter_issuer_unavailable", "Register an evidence authority for the issuer before handover.")
    if len(body["new_reporter_identity"]) > 255:
        raise Problem(422, "invalid_reporter_subject", "The reporter subject exceeds the identity limit.")
    row = execute(conn, f"""
        UPDATE workload SET reporter_generation=reporter_generation+1, config_revision=config_revision+1,
            reporter_identity=:subject,reporter_issuer=:issuer
        WHERE workload_id=:id RETURNING {inventory.FIELDS}
    """, id=workload["id"], subject=body["new_reporter_identity"], issuer=issuer).mappings().one()
    audit(conn, principal, "workload.reporter_handover", {
        "id": str(workload["id"]), "generation": row["generation"], "reason": body["reason"],
    })
    return inventory.clean(row)
