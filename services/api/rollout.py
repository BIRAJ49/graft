"""Scoped workload exclusions and assessment reads."""

from datetime import UTC, datetime
from uuid import uuid4

from domain.commands import Problem, forbidden, not_found
from services.api import inventory, workflow
from services.api.database import audit, execute

EXCLUSION_FIELDS = "exclusion_id,workload_id,expires_at,revoked_at"


def authorize(conn, principal, campaign, repo, workload, *, change=False):
    workflow.authorize_read(conn, principal, campaign, repo)
    if change and (principal.role not in ("admin", "campaign_owner") or not principal.has_access(repo, "manage")):
        raise forbidden()
    row = execute(conn, """
        SELECT w.frozen_module,w.frozen_profile
        FROM target_workload w JOIN campaign_scope USING (tenant_id,campaign_id)
        WHERE w.campaign_id=:cid AND w.repo_id=:repo AND w.workload_id=:workload
    """, cid=campaign, repo=repo, workload=workload).mappings().one_or_none()
    if row is None:
        raise not_found()
    return row


def exclude(conn, principal, campaign, repo, workload, body):
    expires_at = datetime.fromisoformat(body["expires_at"]).astimezone(UTC)
    if expires_at <= datetime.now(UTC):
        raise Problem(422, "invalid_expiry", "Set the exclusion to expire in the future.")
    exclusion = uuid4()
    row = execute(conn, f"""
        INSERT INTO workload_exclusion(tenant_id,campaign_id,repo_id,workload_id,exclusion_id,
            actor,reason,evidence_ref,expires_at)
        VALUES (:t,:cid,:repo,:workload,:id,:actor,:reason,:ref,:expiry) RETURNING {EXCLUSION_FIELDS}
    """, t=principal.tenant_id, cid=campaign, repo=repo, workload=workload, id=exclusion,
        actor=principal.actor, reason=body["reason"], ref=body["evidence_ref"], expiry=expires_at).mappings().one()
    audit(conn, principal, "workload.excluded", {"id": str(exclusion), "reason": body["reason"]})
    return inventory.clean(row)


def revoke(conn, principal, campaign, repo, workload, exclusion, body):
    keys = {"cid": campaign, "repo": repo, "workload": workload, "id": exclusion}
    scope = "campaign_id=:cid AND repo_id=:repo AND workload_id=:workload AND exclusion_id=:id"
    row = execute(conn, f"""
        UPDATE workload_exclusion SET revoked_at=now() WHERE {scope} AND revoked_at IS NULL
        RETURNING {EXCLUSION_FIELDS}
    """, **keys).mappings().one_or_none()
    if row is not None:
        audit(conn, principal, "workload.exclusion_revoked", {"id": str(exclusion), "reason": body["reason"]})
    else:
        row = execute(conn, f"SELECT {EXCLUSION_FIELDS} FROM workload_exclusion WHERE {scope}", **keys).mappings().one_or_none()
        if row is None:
            raise not_found()
    return inventory.clean(row)


def assessments(conn, campaign, repo, binding, page, limit):
    rows = execute(conn, """
        SELECT assessment_id,artifact_digest,built_sha,result,assessed_at
        FROM artifact_assessment WHERE campaign_id=:cid AND repo_id=:repo
          AND module_name=:module AND build_profile=:profile
          AND (CAST(:after AS uuid) IS NULL OR assessment_id>:after)
        ORDER BY assessment_id LIMIT :size
    """, cid=campaign, repo=repo, module=binding["frozen_module"], profile=binding["frozen_profile"],
        after=page.position, size=limit + 1).mappings()
    return page.result([inventory.clean(row) for row in rows], limit, lambda item: item["assessment_id"])


def artifact(conn, campaign, repo, binding, assessment):
    key = execute(conn, """
        SELECT evidence_ref FROM artifact_assessment WHERE campaign_id=:cid AND repo_id=:repo
            AND module_name=:module AND build_profile=:profile AND assessment_id=:id
    """, cid=campaign, repo=repo, module=binding["frozen_module"], profile=binding["frozen_profile"],
        id=assessment).scalar_one_or_none()
    if key is None:
        raise not_found()
    return key
