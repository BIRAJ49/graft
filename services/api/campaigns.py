"""Draft campaign persistence and repository-scoped projections."""

from collections import defaultdict
from datetime import UTC
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder

from domain.commands import Problem, digest, forbidden, not_found, require_revision
from services.api.database import audit, execute, json_value, repository

SUMMARY_QUERY = """
    SELECT s.*, CASE WHEN s.preview_ready THEN 'ready'
                    ELSE read_preview_job_state(s.campaign_id,s.revision) END AS preview_state
    FROM read_campaign_summaries(:issuer,:subject) s
"""
SUMMARY_COUNTS = (
    "repositories",
    "workloads",
    "unmapped_repositories",
    "unmapped_workloads",
)


def _identity(principal):
    return {"issuer": principal.claims.issuer, "subject": principal.claims.subject}


def _summary(row):
    return {
        "view": "summary",
        "id": str(row["campaign_id"]),
        "state": row["state"],
        "revision": row["revision"],
        "created_at": row["created_at"].astimezone(UTC).isoformat(),
        "preview_ready": row["preview_ready"],
        "preview_state": row["preview_state"],
        "preview_summary": {key: row[key] for key in SUMMARY_COUNTS},
    }


def visible_summary(conn, principal, campaign_id):
    row = (
        execute(
            conn,
            SUMMARY_QUERY + " WHERE campaign_id=:campaign_id",
            campaign_id=campaign_id,
            **_identity(principal),
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_found()
    return _summary(row)


def list_campaigns(conn, principal, page, limit):
    created, identity = page.position or (None, None)
    rows = execute(
        conn,
        SUMMARY_QUERY
        + """
        WHERE CAST(:created AS timestamptz) IS NULL OR
              (created_at,campaign_id)<(CAST(:created AS timestamptz),CAST(:identity AS uuid))
        ORDER BY created_at DESC,campaign_id DESC LIMIT :size
        """,
        created=created,
        identity=identity,
        size=limit + 1,
        **_identity(principal),
    ).mappings()
    return page.result(
        [_summary(row) for row in rows],
        limit,
        lambda item: [item["created_at"], item["id"]],
    )


def _campaign(conn, campaign_id, *, lock=False):
    query = """
        SELECT c.*, s.scope_digest,
               CASE WHEN c.preview_ready THEN 'ready'
                    ELSE read_preview_job_state(c.campaign_id,c.revision) END AS preview_state
        FROM campaign c LEFT JOIN campaign_scope s USING (tenant_id,campaign_id)
        WHERE c.campaign_id=:campaign_id
    """
    if lock:
        query += " FOR UPDATE OF c"
    row = execute(conn, query, campaign_id=campaign_id).mappings().one_or_none()
    if row is None:
        raise not_found()
    return row


def _can_read_all_targets(conn, principal, campaign_id, minimum="read"):
    ids = execute(
        conn, "SELECT repo_id FROM target WHERE campaign_id=:id", id=campaign_id
    ).scalars()
    return all(principal.has_access(repo_id, minimum) for repo_id in ids)


def _detail(row, *, whole_scope, can_edit):
    result = {
        "view": "seed",
        "can_edit": can_edit,
        "id": str(row["campaign_id"]),
        "state": row["state"],
        "revision": row["revision"],
        "created_at": row["created_at"].astimezone(UTC).isoformat(),
        "preview_ready": row["preview_ready"],
        "preview_state": row["preview_state"],
        "policy_digest": row["policy_digest"],
        "seed_repo_id": row["seed_repo_id"],
        "seed_pr_number": row["seed_pr_number"],
        "library_coordinate": row["library_coordinate"],
        "target_version": row["target_version"],
        "selected_paths": row["seed_selection"]["paths"],
        "engine_kind": row["selected_engine_kind"],
        "engine_bundle": row["selected_engine_bundle"],
    }
    optional = {
        "selected_hunks": row["seed_selection"].get("hunks"),
        "requested_fix_criteria": row["seed_selection"].get("requested_fix_criteria"),
        "predecessor_id": row["predecessor_id"],
        "seed_before": row["seed_before"],
        "seed_after": row["seed_after"],
        "shadow_ranker_bundle": row["selected_shadow_ranker_bundle"],
        "scope_digest": row["scope_digest"] if whole_scope else None,
        "preview_digest": row["preview_digest"] if whole_scope else None,
        "preview_summary": row["preview_summary"] if whole_scope else None,
        "fix_criteria_digest": row["fix_criteria_digest"],
        "preview_evaluator_bundle": row["preview_evaluator_bundle"],
    }
    result.update({key: value for key, value in optional.items() if value is not None})
    return jsonable_encoder(result)


def read_campaign(conn, principal, campaign_id):
    summary = visible_summary(conn, principal, campaign_id)
    row = _campaign(conn, campaign_id)
    if not principal.has_access(row["seed_repo_id"]):
        return summary
    detail = _detail(
        row,
        whole_scope=_can_read_all_targets(conn, principal, campaign_id),
        can_edit=(
            row["state"] == "draft"
            and row["scope_digest"] is None
            and principal.role in {"admin", "campaign_owner"}
            and _can_read_all_targets(conn, principal, campaign_id, minimum="manage")
        ),
    )
    if predecessor := row["predecessor_id"]:
        parent = execute(
            conn,
            SUMMARY_QUERY + " WHERE campaign_id=:campaign_id",
            campaign_id=predecessor,
            **_identity(principal),
        ).first()
        if parent is None:
            detail.pop("predecessor_id", None)
    return detail


def _require_campaign_role(principal):
    if principal.role not in {"admin", "campaign_owner"}:
        raise forbidden()


def _require_target_access(principal, repo_id):
    if not principal.has_access(repo_id):
        raise not_found()
    if not principal.has_access(repo_id, "manage"):
        raise forbidden()


def authorize_selection(conn, principal, payload):
    _require_campaign_role(principal)
    seed = payload["seed_repo_id"]
    if not principal.has_access(seed):
        raise not_found()
    if not repository(conn, seed)["available"]:
        raise Problem(409, "repository_disabled", "The seed repository is disabled.")

    for item in payload["scope"]:
        repo_id = item["repo_id"]
        _require_target_access(principal, repo_id)
        if not repository(conn, repo_id)["available"]:
            raise Problem(
                409, "repository_disabled", "A selected repository is disabled."
            )
    if predecessor := payload.get("predecessor_id"):
        visible_summary(conn, principal, UUID(predecessor))


def authorize_existing(conn, principal, campaign_id):
    visible_summary(conn, principal, campaign_id)
    _require_campaign_role(principal)
    row = _campaign(conn, campaign_id, lock=True)
    if not principal.has_access(row["seed_repo_id"]):
        raise forbidden()
    ids = execute(
        conn, "SELECT repo_id FROM target WHERE campaign_id=:id", id=campaign_id
    ).scalars()
    if not all(principal.has_access(repo_id, "manage") for repo_id in ids):
        raise forbidden()
    return row


def _engine(conn, selection, old):
    if not selection and old is not None:
        selection = {
            "engine_kind": old["selected_engine_kind"],
            "engine_bundle": old["selected_engine_bundle"],
            "shadow_ranker_bundle": old["selected_shadow_ranker_bundle"],
        }
    if not selection:
        baseline = execute(
            conn,
            """
            SELECT bundle_digest FROM bundle_approval
            WHERE purpose='rule_baseline' AND withdrawn_at IS NULL
            ORDER BY approved_at DESC,bundle_digest DESC LIMIT 1
            """,
        ).scalar_one_or_none()
        if baseline is None:
            raise Problem(
                409,
                "baseline_unavailable",
                "No approved deterministic baseline is available.",
            )
        return "rule_baseline", baseline, None
    kind = selection["engine_kind"]
    primary = selection["engine_bundle"]
    shadow = selection.get("shadow_ranker_bundle")
    for purpose, bundle in [(kind, primary), ("ranker", shadow)]:
        if bundle is None:
            continue
        approved = execute(
            conn,
            """
            SELECT 1 FROM bundle_approval
            WHERE purpose=:purpose AND bundle_digest=:bundle AND withdrawn_at IS NULL
            """,
            purpose=purpose,
            bundle=bundle,
        ).scalar_one_or_none()
        if approved is None:
            raise Problem(
                409,
                "bundle_unavailable",
                "A selected bundle is unavailable or withdrawn.",
                "engine_selection",
            )
    return kind, primary, shadow


def _validate_predecessor(conn, campaign_id, predecessor):
    if predecessor is None:
        return
    circular = execute(
        conn,
        """
        WITH RECURSIVE ancestors AS (
            SELECT campaign_id,predecessor_id FROM campaign WHERE campaign_id=:predecessor
            UNION
            SELECT c.campaign_id,c.predecessor_id FROM campaign c
            JOIN ancestors a ON c.campaign_id=a.predecessor_id
        )
        SELECT EXISTS (SELECT 1 FROM ancestors WHERE campaign_id=:campaign_id)
        """,
        predecessor=predecessor,
        campaign_id=campaign_id,
    ).scalar_one()
    if circular:
        raise Problem(
            422,
            "invalid_predecessor",
            "A campaign predecessor would create a cycle.",
            "predecessor_id",
        )


def save_draft(conn, principal, payload, old=None):
    tenant = execute(conn, "SELECT policy,policy_digest FROM tenant").mappings().one()
    if old is not None:
        require_revision(old["revision"], payload["expected_revision"])
        if old["state"] != "draft" or old["scope_digest"] is not None:
            raise Problem(
                409, "campaign_sealed", "Only an unsealed draft can be edited."
            )
    if payload["policy_digest"] != tenant["policy_digest"]:
        raise Problem(
            409,
            "stale_policy",
            "Read tenant settings and refresh the policy digest.",
            "policy_digest",
        )

    campaign_id = old["campaign_id"] if old is not None else uuid4()
    revision = old["revision"] + 1 if old is not None else 1
    predecessor = (
        UUID(payload["predecessor_id"]) if "predecessor_id" in payload else None
    )
    _validate_predecessor(conn, campaign_id, predecessor)
    kind, primary, shadow = _engine(conn, payload.get("engine_selection"), old)
    selection = {"version": 1, "paths": payload["selected_paths"]}
    if "selected_hunks" in payload:
        selection["hunks"] = payload["selected_hunks"]
    if "fix_criteria" in payload:
        selection["requested_fix_criteria"] = payload["fix_criteria"]

    inputs = {
        "campaign_id": campaign_id,
        "seed_repo_id": payload["seed_repo_id"],
        "seed_pr_number": payload["seed_pr_number"],
        "library_coordinate": payload["library_coordinate"],
        "target_version": payload["target_version"],
        "seed_selection": json_value(selection),
        "predecessor_id": predecessor,
        "policy_snapshot": json_value(tenant["policy"]),
        "policy_digest": tenant["policy_digest"],
        "engine_kind": kind,
        "engine_bundle": primary,
        "shadow_ranker_bundle": shadow,
        "revision": revision,
    }
    if old is None:
        execute(
            conn,
            """
            INSERT INTO campaign (
                tenant_id,campaign_id,seed_repo_id,seed_pr_number,seed_selection,predecessor_id,
                library_coordinate,target_version,policy_snapshot,policy_digest,state,created_by,revision,
                selected_engine_kind,selected_engine_bundle,selected_shadow_ranker_bundle
            ) VALUES (
                :tenant_id,:campaign_id,:seed_repo_id,:seed_pr_number,CAST(:seed_selection AS jsonb),:predecessor_id,
                :library_coordinate,:target_version,CAST(:policy_snapshot AS jsonb),:policy_digest,'draft',:actor,:revision,
                :engine_kind,:engine_bundle,:shadow_ranker_bundle
            )
            """,
            tenant_id=principal.tenant_id,
            actor=principal.actor,
            **inputs,
        )
    else:
        execute(
            conn,
            """
            UPDATE campaign SET seed_repo_id=:seed_repo_id,seed_pr_number=:seed_pr_number,
                seed_selection=CAST(:seed_selection AS jsonb),predecessor_id=:predecessor_id,
                library_coordinate=:library_coordinate,target_version=:target_version,
                policy_snapshot=CAST(:policy_snapshot AS jsonb),policy_digest=:policy_digest,revision=:revision,
                selected_engine_kind=:engine_kind,selected_engine_bundle=:engine_bundle,
                selected_shadow_ranker_bundle=:shadow_ranker_bundle,
                seed_before=NULL,seed_after=NULL,preview_digest=NULL,preview_manifest_ref=NULL,
                preview_evaluator_bundle=NULL,preview_summary=NULL,fix_criteria=NULL,fix_criteria_digest=NULL
            WHERE campaign_id=:campaign_id
            """,
            **inputs,
        )
        # Delete dependent rows before replacing the unsealed draft scope.
        execute(
            conn,
            "DELETE FROM campaign_inventory_gap WHERE campaign_id=:id",
            id=campaign_id,
        )
        execute(
            conn, "DELETE FROM target_workload WHERE campaign_id=:id", id=campaign_id
        )
        execute(conn, "DELETE FROM target WHERE campaign_id=:id", id=campaign_id)

    _persist_scope(conn, principal, campaign_id, payload["scope"])
    job = {
        "campaign_id": str(campaign_id),
        "revision": revision,
        "input_digest": digest(payload),
        "requester": {"issuer":principal.claims.issuer,"subject":principal.claims.subject},
    }
    execute(
        conn,
        """
        INSERT INTO work_item (tenant_id,job_id,operation_key,kind,job_class,payload,state)
        VALUES (:tenant_id,:job_id,:operation_key,'preview','interactive_preview',CAST(:payload AS jsonb),'queued')
        """,
        tenant_id=principal.tenant_id,
        job_id=uuid4(),
        operation_key=f"preview:{campaign_id}:{revision}:{job['input_digest']}",
        payload=json_value(job),
    )
    audit(
        conn,
        principal,
        "campaign.created" if old is None else "campaign.draft_updated",
        {"campaign_id": str(campaign_id), "revision": revision},
    )
    return _detail(_campaign(conn, campaign_id), whole_scope=True, can_edit=True)


def _persist_scope(conn, principal, campaign_id, scope):
    if len({item["repo_id"] for item in scope}) != len(scope):
        raise Problem(
            422,
            "duplicate_target",
            "A campaign may select each repository once.",
            "scope",
        )

    for item in scope:
        keys = {
            "tenant_id": principal.tenant_id,
            "campaign_id": campaign_id,
            "repo_id": item["repo_id"],
        }
        profile = execute(
            conn,
            "SELECT 1 FROM build_profile WHERE repo_id=:repo AND profile_digest=:digest",
            repo=item["repo_id"],
            digest=item["build_profile"],
        ).scalar_one_or_none()
        if profile is None:
            raise Problem(
                422,
                "invalid_build_profile",
                "The profile is unavailable for the target.",
                "scope",
            )
        execute(
            conn,
            """
            INSERT INTO target (tenant_id,campaign_id,repo_id,branch,build_profile,required_checks)
            VALUES (:tenant_id,:campaign_id,:repo_id,:branch,:build_profile,CAST(:checks AS jsonb))
            """,
            branch=item["branch"],
            build_profile=item["build_profile"],
            checks=json_value(item["required_checks"]),
            **keys,
        )
        _persist_inventory(conn, keys, item)


def _persist_inventory(conn, keys, item):
    inventory = item["expected_workloads"]
    identities = {(entry["inventory_key"], entry["environment"]) for entry in inventory}
    mapped = [
        UUID(entry["workload_id"]) for entry in inventory if "workload_id" in entry
    ]
    if (
        len(identities) != len(inventory)
        or len(set(mapped)) != len(mapped)
        or set(mapped) != {UUID(workload_id) for workload_id in item["workload_ids"]}
    ):
        raise Problem(
            422,
            "invalid_workload_inventory",
            "Workload mappings must match the unique expected inventory.",
            "scope",
        )
    rows = execute(
        conn,
        """
        SELECT workload_id,service_name,environment,build_module,build_profile_digest FROM workload
        WHERE repo_id=:repo_id AND workload_id=ANY(CAST(:ids AS uuid[])) AND retired_at IS NULL
        """,
        repo_id=keys["repo_id"],
        ids=mapped,
    ).mappings()
    workloads = {row["workload_id"]: row for row in rows}
    for entry in inventory:
        if "workload_id" not in entry:
            execute(
                conn,
                """
                INSERT INTO campaign_inventory_gap (tenant_id,campaign_id,repo_id,inventory_key,environment)
                VALUES (:tenant_id,:campaign_id,:repo_id,:inventory_key,:environment)
                """,
                **keys,
                **entry,
            )
            continue
        workload = workloads.get(UUID(entry["workload_id"]))
        if workload is None or (workload["service_name"], workload["environment"]) != (
            entry["inventory_key"],
            entry["environment"],
        ):
            raise Problem(
                422,
                "invalid_workload_mapping",
                "A workload binding does not match the expected service.",
                "scope",
            )
        execute(
            conn,
            """
            INSERT INTO target_workload (tenant_id,campaign_id,repo_id,workload_id,frozen_module,frozen_profile)
            VALUES (:tenant_id,:campaign_id,:repo_id,:workload_id,:build_module,:build_profile_digest)
            """,
            **keys,
            **workload,
        )


def reject_unready_activation(row, payload):
    require_revision(row["revision"], payload["expected_revision"])
    if payload["action"] == "activate" and (
        row["state"] != "draft"
        or row["seed_before"] is None
        or row["seed_after"] is None
        or row["preview_digest"] != payload["preview_digest"]
    ):
        raise Problem(
            409,
            "preview_unresolved",
            "Activation requires the current resolved preview.",
            "preview_digest",
        )
    raise Problem(
        501,
        "action_unavailable",
        "This campaign action requires the orchestration milestone.",
    )


def list_targets(conn, principal, campaign_id, page, limit, filters):
    visible_summary(conn, principal, campaign_id)
    rows = (
        execute(
            conn,
            """
        SELECT t.repo_id,t.branch,t.decision,t.build_profile,t.indexed_sha,t.decision_evidence,
               t.required_checks,r.full_name,r.owner_team,a.attempt_no AS current_attempt
        FROM target t JOIN repository r USING (tenant_id,repo_id)
        LEFT JOIN attempt a ON (a.tenant_id,a.campaign_id,a.repo_id)=(t.tenant_id,t.campaign_id,t.repo_id)
            AND a.is_current
        WHERE t.campaign_id=:campaign_id AND t.repo_id=ANY(CAST(:visible AS bigint[]))
          AND t.repo_id>:after_repo AND (CAST(:repo_id AS bigint) IS NULL OR t.repo_id=:repo_id)
          AND (
            (CAST(:environment AS text) IS NULL AND CAST(:status AS text) IS NULL)
            OR EXISTS (
                SELECT 1 FROM current_workload_evidence e JOIN workload w USING (tenant_id,repo_id,workload_id)
                WHERE (e.tenant_id,e.campaign_id,e.repo_id)=(t.tenant_id,t.campaign_id,t.repo_id)
                  AND (CAST(:environment AS text) IS NULL OR w.environment=:environment)
                  AND (CAST(:status AS text) IS NULL OR e.status=:status)
            )
            OR ((CAST(:status AS text) IS NULL OR :status='unknown') AND EXISTS (
                SELECT 1 FROM campaign_inventory_gap g
                WHERE (g.tenant_id,g.campaign_id,g.repo_id)=(t.tenant_id,t.campaign_id,t.repo_id)
                  AND (CAST(:environment AS text) IS NULL OR g.environment=:environment)
            ))
            OR (CAST(:environment AS text) IS NULL AND :status='unknown' AND NOT EXISTS (
                SELECT 1 FROM target_workload tw
                WHERE (tw.tenant_id,tw.campaign_id,tw.repo_id)=(t.tenant_id,t.campaign_id,t.repo_id)
            ))
          )
        ORDER BY t.repo_id LIMIT :size
        """,
            campaign_id=campaign_id,
            visible=list(principal.grants),
            after_repo=page.position or 0,
            size=limit + 1,
            **filters,
        )
        .mappings()
        .all()
    )
    items = [_target_defaults(row) for row in rows]
    result = page.result(items, limit, lambda item: item["repo_id"])
    _attach_evidence(conn, campaign_id, result["items"])
    return result


def _target_defaults(row):
    return {key: value for key, value in row.items() if value is not None}


def _attach_evidence(conn, campaign_id, items):
    if not items:
        return
    params = {
        "campaign_id": campaign_id,
        "repo_ids": [item["repo_id"] for item in items],
    }
    rollouts = defaultdict(list)
    rows = execute(
        conn,
        """
        SELECT e.repo_id,w.environment,e.workload_id,e.status,e.regression,e.disposition,e.workload_state,
               e.observed_at,e.last_observed_at,e.generation,e.revision,e.exclusion_id,
               e.exclusion_expires_at AS exemption_expires_at,
               e.active_artifact_digests::text[] AS active_artifact_digests
        FROM current_workload_evidence e JOIN workload w USING (tenant_id,repo_id,workload_id)
        WHERE e.campaign_id=:campaign_id AND e.repo_id=ANY(CAST(:repo_ids AS bigint[]))
        ORDER BY e.repo_id,e.workload_id
        """,
        **params,
    ).mappings()
    for row in rows:
        rollouts[row["repo_id"]].append(
            jsonable_encoder(
                {
                    key: value
                    for key, value in row.items()
                    if key != "repo_id" and value is not None
                }
            )
        )
    gaps = defaultdict(list)
    rows = execute(
        conn,
        """
        SELECT repo_id,inventory_key,environment FROM campaign_inventory_gap
        WHERE campaign_id=:campaign_id AND repo_id=ANY(CAST(:repo_ids AS bigint[]))
        ORDER BY repo_id,inventory_key,environment
        """,
        **params,
    ).mappings()
    for row in rows:
        gaps[row["repo_id"]].append(
            {"inventory_key": row["inventory_key"], "environment": row["environment"]}
        )
    for item in items:
        repo_id = item["repo_id"]
        item["workloads"] = rollouts[repo_id]
        item["workload_ids"] = [row["workload_id"] for row in item["workloads"]]
        item["unmapped_workloads"] = gaps[repo_id]
        item["mapping_gap"] = (
            bool(item["unmapped_workloads"]) or not item["workload_ids"]
        )
