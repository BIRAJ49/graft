"""Read the existing Graft coverage projection with delegated CloudWard identity."""

import time
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from domain.commands import Problem, not_found
from services.api.config import Config
from services.api.database import execute, repository
from services.api.session import Claims, Tokens

PURPOSE = "cloudward-patch-status-v1"
MAX_ASSERTION_AGE_SECONDS = 60
MAX_CAMPAIGNS = 20
ArtifactDigest = Annotated[str, StringConstraints(pattern=r"^sha256:[a-f0-9]{64}$")]
CommitSha = Annotated[str, StringConstraints(pattern=r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$")]
CheckResult = Literal["passed", "failed", "unresolved"]
router = APIRouter(prefix="/internal/v1/cloudward", include_in_schema=False)


class ReadAssertion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: UUID
    user_id: UUID
    workload_id: UUID
    expires_at: int = Field(strict=True)


class VerificationSummary(BaseModel):
    attempt: int = Field(ge=1, le=2_147_483_647)
    state: Literal[
        "planned", "verifying", "ready", "failed", "superseded", "declined", "deferred", "needs_review"
    ]
    scope_complete: bool | None


class PublicationSummary(BaseModel):
    attempt: int = Field(ge=1, le=2_147_483_647)
    state: Literal["publishing", "abandoned", "open", "closed", "merged"]
    pr_number: int | None = Field(ge=1, le=9_007_199_254_740_991)
    head_sha: CommitSha | None
    merge_sha: CommitSha | None
    head_verification: CheckResult | None
    merge_group_verification: CheckResult | None
    merge_verification: CheckResult | None
    observed_at: datetime | None


class CampaignCoverage(BaseModel):
    campaign_id: UUID
    campaign_state: Literal["draft", "active", "paused", "closed", "canceled"]
    status: Literal["unknown", "pending", "partial", "fixed", "regressed", "unaffected"]
    disposition: Literal["in_scope", "excluded", "unaffected"]
    regression: bool
    last_observed_at: datetime | None
    active_artifact_digests: list[ArtifactDigest] = Field(max_length=256)
    verification: VerificationSummary | None = None
    publication: PublicationSummary | None = None


class WorkloadPatchStatus(BaseModel):
    workload_id: UUID
    repo_id: int
    repository: str
    environment: str
    campaigns: list[CampaignCoverage] = Field(max_length=MAX_CAMPAIGNS)
    truncated: bool


def authenticate_read(config: Config, authorization: str | None, workload_id: UUID) -> Claims:
    key = config.cloudward_read_key.get_secret_value()
    if not key:
        raise not_found()
    scheme, _, token = (authorization or "").partition(" ")
    now = time.time()
    try:
        if scheme.lower() != "bearer" or not 0 < len(token) <= 2048:
            raise ValueError("Invalid authorization")
        assertion = ReadAssertion.model_validate(Tokens(key).open(PURPOSE, token))
        if assertion.workload_id != workload_id or assertion.expires_at > now + MAX_ASSERTION_AGE_SECONDS:
            raise ValueError("Invalid assertion scope or expiration")
    except (ValueError, KeyError, TypeError, ValidationError) as error:
        raise Problem(401, "invalid_cloudward_assertion", "The CloudWard assertion is invalid.") from error
    for binding in config.cloudward_identities:
        if (binding.workspace_id, binding.user_id) == (assertion.workspace_id, assertion.user_id):
            return Claims(
                tenant_id=binding.tenant_id,
                issuer=binding.issuer,
                subject=binding.subject,
                csrf_token="",
                issued_at=0,
            )
    raise not_found()


@router.get(
    "/workloads/{workload_id}/patch-status",
    response_model=WorkloadPatchStatus,
    response_model_exclude_unset=True,
)
def workload_patch_status(
    workload_id: UUID,
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    include_verification: Annotated[bool, Query()] = False,
    include_publication: Annotated[bool, Query()] = False,
):
    claims = authenticate_read(request.app.state.config, authorization, workload_id)
    with request.app.state.db.transaction(claims) as (conn, principal):
        workload = execute(
            conn,
            """SELECT repo_id, environment FROM workload
               WHERE workload_id=:workload_id AND retired_at IS NULL""",
            workload_id=workload_id,
        ).mappings().one_or_none()
        if workload is None or not principal.has_access(workload["repo_id"]):
            raise not_found()
        repo = repository(conn, workload["repo_id"])
        if not repo["available"]:
            raise not_found()
        coverage = execute(
            conn,
            """
            SELECT e.campaign_id, c.state AS campaign_state, e.status, e.disposition,
                   e.regression, e.last_observed_at,
                   CASE WHEN e.status = 'unknown' THEN ARRAY[]::text[]
                        ELSE COALESCE(e.active_artifact_digests::text[], ARRAY[]::text[])
                   END AS active_artifact_digests,
                   CASE WHEN a.attempt_no IS NOT NULL THEN jsonb_build_object(
                       'attempt', a.attempt_no, 'state', a.state, 'scope_complete', a.scope_complete
                   ) END AS verification,
                   CASE WHEN p.pr_id IS NOT NULL THEN jsonb_build_object(
                       'attempt', p.attempt_no, 'state', p.state, 'pr_number', p.pr_number,
                       'head_sha', p.current_head_sha, 'merge_sha', p.merge_sha,
                       'head_verification', v.head_result, 'merge_group_verification', v.group_result,
                       'merge_verification', v.merge_result, 'observed_at', o.recorded_at
                   ) END AS publication
            FROM current_workload_evidence e
            JOIN campaign c USING (tenant_id, campaign_id)
            LEFT JOIN repository seed
                ON (seed.tenant_id, seed.repo_id) = (c.tenant_id, c.seed_repo_id)
            LEFT JOIN installation seed_installation
                ON (seed_installation.tenant_id, seed_installation.installation_id)
                 = (seed.tenant_id, seed.installation_id)
            LEFT JOIN attempt a
                ON (a.tenant_id, a.campaign_id, a.repo_id) = (e.tenant_id, e.campaign_id, e.repo_id)
                AND a.is_current AND :include_verification
                AND c.seed_repo_id = ANY(CAST(:readable_repositories AS bigint[]))
                AND seed.enabled AND seed_installation.enabled
            LEFT JOIN LATERAL (
                SELECT p.* FROM pull_request p
                JOIN fixture_publication_intent i USING (tenant_id, pr_id)
                WHERE (p.tenant_id, p.campaign_id, p.repo_id) = (e.tenant_id, e.campaign_id, e.repo_id)
                  AND :include_publication AND seed.enabled AND seed_installation.enabled
                  AND (:can_review_target OR c.seed_repo_id = ANY(CAST(:readable_repositories AS bigint[])))
                ORDER BY (p.state IN ('publishing', 'open', 'merged')) DESC,
                         p.attempt_no DESC, p.created_at DESC, p.pr_id DESC
                LIMIT 1
            ) p ON true
            LEFT JOIN LATERAL (
                SELECT checks, recorded_at FROM fixture_pr_observation o
                WHERE (o.tenant_id, o.pr_id) = (p.tenant_id, p.pr_id)
                ORDER BY provider_revision DESC
                LIMIT 1
            ) o ON true
            LEFT JOIN LATERAL (
                SELECT max(result) FILTER (
                           WHERE context='head' AND checked_sha=p.current_head_sha
                       ) AS head_result,
                       max(result) FILTER (
                           WHERE context='merge_group' AND p.state='open'
                       ) AS group_result,
                       max(result) FILTER (
                           WHERE context='merge_result' AND checked_sha=p.merge_sha AND p.state='merged'
                       ) AS merge_result
                FROM jsonb_to_recordset(o.checks) AS checks(context text, checked_sha text, result text)
            ) v ON true
            WHERE e.workload_id=:workload_id AND e.repo_id=:repo_id
            ORDER BY c.created_at DESC, e.campaign_id DESC
            LIMIT :size
            """,
            workload_id=workload_id,
            repo_id=workload["repo_id"],
            include_verification=include_verification,
            include_publication=include_publication,
            can_review_target=(
                principal.role in ("maintainer", "admin", "campaign_owner")
                and principal.has_access(workload["repo_id"], "review")
            ),
            readable_repositories=[repo_id for repo_id in principal.grants if principal.has_access(repo_id)],
            size=MAX_CAMPAIGNS + 1,
        ).mappings().all()
        campaigns = [dict(item) for item in coverage[:MAX_CAMPAIGNS]]
        for item in campaigns:
            if not include_verification:
                item.pop("verification", None)
            if not include_publication:
                item.pop("publication", None)
        return {
            "workload_id": workload_id,
            "repo_id": workload["repo_id"],
            "repository": repo["full_name"],
            "environment": workload["environment"],
            "campaigns": campaigns,
            "truncated": len(coverage) > MAX_CAMPAIGNS,
        }
