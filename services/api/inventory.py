"""Week 3 repository-scoped workload commands and recorded seed provider."""

import json
from uuid import uuid4

from fastapi.encoders import jsonable_encoder

from domain.commands import Problem, forbidden, not_found, require_revision
from services.api.config import ROOT
from services.api.database import audit, execute, repository


def read_seed(conn, principal, repo, pr, config):
    from services.api.source_broker import read_seed as read_provider_seed
    return read_provider_seed(conn, principal, config, repo, pr)


FIELDS = """workload_id AS id,repo_id,service_name AS service,environment,reporter_identity,
 reporter_generation AS generation,extract(epoch FROM max_evidence_age)::bigint AS max_age_seconds,
 build_module,build_profile_digest,reporter_issuer,config_revision,
 CASE WHEN retired_at IS NULL THEN 'active' ELSE 'retired' END AS state,retired_at,retirement_reason"""


def clean(row):
    return jsonable_encoder({k: v for k, v in row.items() if v is not None})


def list_workloads(conn, principal, page, limit, state):
    rows = execute(
        conn,
        f"""SELECT {FIELDS} FROM workload
        WHERE repo_id=ANY(CAST(:repos AS bigint[])) AND
        (CAST(:after AS uuid) IS NULL OR workload_id>CAST(:after AS uuid))
        AND (:state='all' OR (:state='active' AND retired_at IS NULL) OR (:state='retired' AND retired_at IS NOT NULL))
        ORDER BY workload_id LIMIT :size""",
        repos=list(principal.grants),
        after=page.position,
        state=state,
        size=limit + 1,
    ).mappings()
    return page.result([clean(r) for r in rows], limit, lambda r: r["id"])


def authorize_repo(conn, principal, repo):
    if not principal.has_access(repo):
        raise not_found()
    principal.require_admin(recent=True)
    if not principal.has_access(repo, "manage"):
        raise forbidden()
    repository(conn, repo)


def register(conn, principal, p):
    if not repository(conn, p["repo_id"])["available"]:
        raise Problem(409, "repository_disabled", "Repository is disabled.")
    if not execute(
        conn,
        """SELECT 1 FROM build_profile_module WHERE repo_id=:repo_id
        AND profile_digest=:build_profile_digest AND module_name=:build_module""",
        **p,
    ).scalar_one_or_none():
        raise Problem(
            422,
            "invalid_build_module",
            "Select a registered profile and module.",
            "build_module",
        )
    row = (
        execute(
            conn,
            f"""INSERT INTO workload (tenant_id,workload_id,repo_id,service_name,environment,
        reporter_identity,reporter_issuer,max_evidence_age,build_module,build_profile_digest)
        VALUES (:tenant,:id,:repo_id,:service,:environment,:reporter_identity,:reporter_issuer,
        make_interval(secs=>:max_age_seconds),:build_module,:build_profile_digest)
        ON CONFLICT (tenant_id,repo_id,service_name,environment) WHERE retired_at IS NULL DO NOTHING
        RETURNING {FIELDS}""",
            tenant=principal.tenant_id,
            id=uuid4(),
            **p,
        )
        .mappings()
        .one_or_none()
    )
    if not row:
        raise Problem(
            409,
            "workload_exists",
            "An active service/environment binding already exists.",
        )
    result = clean(row)
    audit(
        conn,
        principal,
        "workload.registered",
        {"id": result["id"], "repo_id": p["repo_id"]},
    )
    return result


def authorize_workload(conn, principal, id):
    row = (
        execute(
            conn,
            f"SELECT {FIELDS} FROM workload WHERE workload_id=:id FOR UPDATE",
            id=id,
        )
        .mappings()
        .one_or_none()
    )
    if not row:
        raise not_found()
    authorize_repo(conn, principal, row["repo_id"])
    return row


def change_workload(conn, principal, row, p, retire=False):
    require_revision(row["config_revision"], p["expected_revision"])
    if row["state"] == "retired":
        raise Problem(
            409,
            "workload_retired",
            "Retirement is terminal. Register a successor binding.",
        )
    update = (
        "retired_at=now(),retirement_reason=:reason"
        if retire
        else "max_evidence_age=make_interval(secs=>:max_age_seconds)"
    )
    result = (
        execute(
            conn,
            f"""UPDATE workload SET {update},config_revision=config_revision+1
        WHERE workload_id=:id RETURNING {FIELDS}""",
            id=row["id"],
            **p,
        )
        .mappings()
        .one()
    )
    audit(
        conn,
        principal,
        "workload.retired" if retire else "workload.updated",
        {"id": str(row["id"]), "reason": p["reason"]},
    )
    return clean(result)
