"""Canonical snapshots of the complete approved campaign scope."""

from uuid import uuid4

import rfc8785

from adapters import oidc
from domain.artifacts import sha
from domain.commands import Problem, not_found, require_revision
from services.api import campaigns, inventory
from services.api.database import audit, execute, json_value, repository
from services.worker.replay import validate_manifest

FIELDS = """snapshot_id,campaign_id,campaign_revision AS revision,captured_at,payload_digest,artifact_ref,
    CASE WHEN signed_at IS NULL THEN 'signing' ELSE 'ready' END AS status"""
PAYLOAD_TYPE = "application/vnd.graft.evidence.v1+json"


def keys(config, tenant):
    return [key for key in config.evidence_signing_keys if key.tenant_id == tenant]


def public_keys(config, tenant):
    return {"keys": [{
        "kid": key.key_id, "kty": "OKP", "crv": "Ed25519", "alg": "EdDSA",
        "x": oidc.b64(bytes.fromhex(key.public_key)), "status": key.status,
    } for key in keys(config, tenant)]}


def authorize(conn, principal, campaign):
    campaigns.visible_summary(conn, principal, campaign)
    row = campaigns._campaign(conn, campaign)
    repos = [row["seed_repo_id"], *execute(
        conn, "SELECT repo_id FROM target WHERE campaign_id=:id", id=campaign,
    ).scalars().all()]
    if any(not principal.has_access(repo) or not repository(conn, repo)["available"] for repo in set(repos)):
        raise not_found()
    if not row["scope_digest"]:
        raise not_found()
    return row


def counts_for(workloads, missing_repos, missing_workloads):
    mapped = {item["workload_id"] for item in workloads}
    named = {(item["repo_id"], item["inventory_key"], item["environment"]) for item in missing_workloads}
    if len(mapped) != len(workloads) or len(named) != len(missing_workloads) or len(set(missing_repos)) != len(missing_repos):
        raise ValueError("Duplicate sealed inventory")
    if set(missing_repos).intersection({item["repo_id"] for item in workloads},) or set(missing_repos).intersection(
        item["repo_id"] for item in missing_workloads
    ):
        raise ValueError("Overlapping repository and workload gaps")
    missing = len(missing_repos) + len(missing_workloads)
    counts = {"denominator": len(workloads) + missing, "fixed": 0, "unaffected": 0, "excluded": 0, "unresolved": missing}
    for workload in workloads:
        if workload["disposition"] == "excluded":
            counts["excluded"] += 1
        elif workload["status"] in ("fixed", "unaffected"):
            counts[workload["status"]] += 1
        else:
            counts["unresolved"] += 1
    return counts


def read_inventory(conn, campaign):
    # A single statement pins all inventory and trust reads to one MVCC snapshot.
    return execute(conn, """
        WITH workload_rows AS (
            SELECT jsonb_strip_nulls(jsonb_build_object(
               'workload_id',e.workload_id,'repo_id',e.repo_id,'status',e.status,
               'disposition',e.disposition,'regression',e.regression,'generation',e.generation,
               'revision',e.revision,'observed_at',e.last_observed_at,'workload_state',e.workload_state,
               'exclusion_id',e.exclusion_id,'exclusion_expires_at',e.exclusion_expires_at,
               'active_digests',CASE WHEN e.status='unknown' THEN '[]'::jsonb
                                ELSE coalesce(to_jsonb(e.active_artifact_digests),'[]'::jsonb) END,
               'assessment_refs',coalesce(eligible.refs,'[]'::jsonb)
            )) AS item, e.repo_id, e.workload_id
            FROM current_workload_evidence e
            JOIN target_workload w USING (tenant_id,campaign_id,repo_id,workload_id)
            JOIN campaign_scope s USING (tenant_id,campaign_id)
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(DISTINCT checked.evidence_ref ORDER BY checked.evidence_ref) AS refs
                FROM unnest(e.active_artifact_digests) image(digest)
                CROSS JOIN LATERAL (
                    SELECT a.evidence_ref FROM artifact_assessment a
                    JOIN build_attestation b ON (b.tenant_id,b.repo_id,b.attestation_ref)
                      =(a.tenant_id,a.repo_id,a.provenance_ref)
                    JOIN trusted_builder t ON (t.tenant_id,t.repo_id,t.builder_id)=(b.tenant_id,b.repo_id,b.builder_id)
                    WHERE (a.tenant_id,a.campaign_id,a.repo_id)=(e.tenant_id,e.campaign_id,e.repo_id)
                      AND a.artifact_digest=image.digest AND a.module_name=w.frozen_module
                      AND a.build_profile=w.frozen_profile AND a.evaluator_bundle=s.evaluator_bundle
                      AND a.fix_criteria_digest=s.fix_criteria_digest
                      AND (b.artifact_digest,b.built_sha,b.module_name,b.build_profile,b.packaged_output_digest,b.dependency_manifest)
                          =(a.artifact_digest,a.built_sha,a.module_name,a.build_profile,a.packaged_output_digest,a.dependency_manifest)
                      AND t.revoked_at IS NULL
                    ORDER BY a.assessed_at DESC,a.assessment_id DESC LIMIT 1
                ) checked WHERE e.status<>'unknown'
            ) eligible ON true
            WHERE e.campaign_id=:id
        ), unmapped_repos AS (
            SELECT t.repo_id FROM target t
            WHERE t.campaign_id=:id
              AND NOT EXISTS (SELECT 1 FROM target_workload w WHERE
                              (w.tenant_id,w.campaign_id,w.repo_id)=(t.tenant_id,t.campaign_id,t.repo_id))
              AND NOT EXISTS (SELECT 1 FROM campaign_inventory_gap g WHERE
                              (g.tenant_id,g.campaign_id,g.repo_id)=(t.tenant_id,t.campaign_id,t.repo_id))
        )
        SELECT statement_timestamp() AS captured_at,
            coalesce((SELECT jsonb_agg(item ORDER BY repo_id,workload_id) FROM workload_rows),'[]'::jsonb) AS workloads,
            coalesce((SELECT jsonb_agg(repo_id ORDER BY repo_id) FROM unmapped_repos),'[]'::jsonb) AS unmapped_repo_ids,
            coalesce((SELECT jsonb_agg(jsonb_build_object('repo_id',repo_id,'inventory_key',inventory_key,'environment',environment)
                                      ORDER BY repo_id,inventory_key,environment)
                      FROM campaign_inventory_gap WHERE campaign_id=:id),'[]'::jsonb) AS unmapped_workloads
    """, id=campaign).mappings().one()


def capture(conn, principal, row, body, config, *, closing=False):
    require_revision(row["revision"], body["expected_revision"])
    authorize(conn, principal, row["campaign_id"])
    active = next((key for key in keys(config, principal.tenant_id) if key.status == "active"), None)
    if active is None:
        raise Problem(503, "signing_unavailable", "Configure the tenant evidence signing key.")
    scope = read_inventory(conn, row["campaign_id"])
    counts = counts_for(scope["workloads"], scope["unmapped_repo_ids"], scope["unmapped_workloads"])
    if closing and counts["unresolved"]:
        raise Problem(409, "coverage_unresolved", "Resolve all mapping gaps and workload coverage before closing.")
    snapshot = uuid4()
    captured = scope["captured_at"]
    revision = row["revision"] + int(closing)
    payload = {
        "version": 1, "snapshot_id": str(snapshot), "campaign_id": str(row["campaign_id"]),
        "campaign_revision": revision, "captured_at": captured.isoformat(), "coverage_basis": "approved_campaign_scope",
        "scope_digest": row["scope_digest"], "policy_digest": row["policy_digest"],
        "fix_criteria_digest": row["fix_criteria_digest"], "evaluator_bundle": row["preview_evaluator_bundle"],
        "signing_key_id": active.key_id, "counts": counts,
        "workloads": scope["workloads"], "unmapped_repo_ids": scope["unmapped_repo_ids"],
        "unmapped_workloads": scope["unmapped_workloads"],
    }
    try:
        validate_manifest(payload, "evidence-snapshot")
        canonical = rfc8785.dumps(payload)
        if len(canonical) > 20 * 1024 * 1024:
            raise ValueError("Export exceeds the bounded signing envelope")
    except ValueError:
        raise Problem(409, "snapshot_unavailable", "The sealed inventory exceeds the export contract.") from None
    outcome = execute(conn, f"""
        INSERT INTO evidence_snapshot(tenant_id,campaign_id,snapshot_id,campaign_revision,
            captured_at,payload,canonical_payload,payload_digest)
        VALUES (:t,:campaign,:snapshot,:revision,:captured,CAST(:payload AS jsonb),:canonical,:digest)
        RETURNING {FIELDS}
    """, t=principal.tenant_id, campaign=row["campaign_id"], snapshot=snapshot, revision=revision, captured=captured,
        payload=json_value(payload), canonical=canonical, digest=sha(canonical)).mappings().one()
    audit(conn, principal, "evidence.captured", {"snapshot_id": str(snapshot), "reason": body["reason"]})
    return public_view(outcome)


def public_view(row):
    return inventory.clean({key: value for key, value in row.items() if key != "artifact_ref"})


def listing(conn, campaign, page, limit):
    recorded, key = page.position or (None, None)
    rows = execute(conn, f"""
        SELECT {FIELDS} FROM evidence_snapshot WHERE campaign_id=:id
          AND (CAST(:recorded AS timestamptz) IS NULL OR (captured_at,snapshot_id)<(:recorded,:key))
        ORDER BY captured_at DESC,snapshot_id DESC LIMIT :size
    """, id=campaign, recorded=recorded, key=key, size=limit + 1).mappings()
    return page.result([public_view(row) for row in rows], limit, lambda item: [item["captured_at"], item["snapshot_id"]])


def get(conn, campaign, snapshot_id=None, as_of=None):
    row = execute(conn, f"""
        SELECT {FIELDS} FROM evidence_snapshot WHERE campaign_id=:id
          AND (CAST(:snapshot AS uuid) IS NULL OR snapshot_id=:snapshot)
          AND (CAST(:as_of AS timestamptz) IS NULL OR captured_at<=:as_of)
        ORDER BY captured_at DESC,snapshot_id DESC LIMIT 1
    """, id=campaign, snapshot=snapshot_id, as_of=as_of).mappings().one_or_none()
    if row is None:
        raise not_found()
    return row
