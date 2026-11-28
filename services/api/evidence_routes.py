"""HTTP surface for signed rollout evidence."""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import JSONResponse, Response

from domain.artifacts import read_blob
from domain.commands import Problem, digest, not_found
from services.api import builders, campaigns, inventory, preview_artifacts, reporting, rollout, snapshots
from services.api.contracts import validate_request
from services.api.evidence_identity import authenticate

RepoId = Annotated[int, Path(ge=1, le=9_007_199_254_740_991)]
Cursor = Annotated[str | None, Query(max_length=512)]
Limit = Annotated[int, Query(ge=1, le=100)]
ROLLOUT = "/v1/campaigns/{id}/targets/{repo}/workloads/{workload}"


def routes(Payload, command, claims):
    router = APIRouter()

    def receive(request, workload_id, payload, *, heartbeat):
        validate_request("Heartbeat" if heartbeat else "Observation", payload)
        identity = authenticate(request.app.state.config, request.headers.get("Authorization"),
                                "reporter", workload_id, payload["generation"])
        with request.app.state.reporter_db.transaction(identity) as conn:
            status, body = reporting.record(conn, identity, workload_id, payload, heartbeat=heartbeat)
        return JSONResponse(body, status_code=status)

    @router.post("/v1/workloads/{id}/observations", status_code=201)
    def observation(request: Request, id: UUID, payload: Payload):
        return receive(request, id, payload, heartbeat=False)

    @router.post("/v1/workloads/{id}/heartbeats")
    def heartbeat(request: Request, id: UUID, payload: Payload):
        return receive(request, id, payload, heartbeat=True)

    @router.put("/v1/workloads/{id}/reporter")
    def handover(request: Request, id: UUID, payload: Payload):
        return command(request, "Handover", payload, f"/v1/workloads/{id}/reporter", 200,
                       lambda c, p: inventory.authorize_workload(c, p, id),
                       lambda c, p, workload: reporting.handover(c, p, workload, payload, request.app.state.config))

    @router.get("/v1/builders")
    def list_builders(request: Request, cursor: Cursor = None, limit: Limit = 50):
        with request.app.state.db.transaction(claims(request)) as (conn, principal):
            page = request.app.state.tokens.page(principal, "listBuilders", {}, cursor)
            return builders.listing(conn, principal, page, limit)

    @router.post("/v1/builders", status_code=201)
    def register_builder(request: Request, payload: Payload):
        return command(request, "BuilderPolicy", payload, "/v1/builders", 201,
                       lambda c, p: inventory.authorize_repo(c, p, payload["repo_id"]),
                       lambda c, p, _: builders.register(c, p, payload, request.app.state.config))

    @router.post("/v1/builders/{id}/revocations")
    def revoke_builder(request: Request, id: UUID, payload: Payload):
        return command(request, "RevokeBuilder", payload, f"/v1/builders/{id}/revocations", 200,
                       lambda c, p: builders.authorize_revoke(c, p, id),
                       lambda c, p, repo: builders.revoke(c, p, id, repo, payload))

    @router.post("/v1/build-attestations", status_code=201)
    def attestation(request: Request, payload: Payload):
        validate_request("BuildEnvelope", payload)
        config = request.app.state.config
        identity = authenticate(config, request.headers.get("Authorization"), "builder", UUID(payload["builder_id"]))
        with request.app.state.attester_db.transaction(identity) as conn:
            status, body = builders.record(conn, identity, payload, config)
        return JSONResponse(body, status_code=status)

    @router.post(ROLLOUT + "/exclusions", status_code=201)
    def exclude(request: Request, id: UUID, repo: RepoId, workload: UUID, payload: Payload):
        route = ROLLOUT.format(id=id, repo=repo, workload=workload) + "/exclusions"
        return command(request, "ExclusionRequest", payload, route, 201,
                       lambda c, p: rollout.authorize(c, p, id, repo, workload, change=True),
                       lambda c, p, _: rollout.exclude(c, p, id, repo, workload, payload))

    @router.post(ROLLOUT + "/exclusions/{exclusion}/revocations")
    def revoke_exclusion(request: Request, id: UUID, repo: RepoId, workload: UUID, exclusion: UUID, payload: Payload):
        route = ROLLOUT.format(id=id, repo=repo, workload=workload) + f"/exclusions/{exclusion}/revocations"
        return command(request, "Reason", payload, route, 200,
                       lambda c, p: rollout.authorize(c, p, id, repo, workload, change=True),
                       lambda c, p, _: rollout.revoke(c, p, id, repo, workload, exclusion, payload))

    @router.get(ROLLOUT + "/assessments")
    def list_assessments(request: Request, id: UUID, repo: RepoId, workload: UUID,
                         cursor: Cursor = None, limit: Limit = 50):
        with request.app.state.db.transaction(claims(request)) as (conn, principal):
            binding = rollout.authorize(conn, principal, id, repo, workload)
            filters = {"campaign": str(id), "repo": repo, "workload": str(workload)}
            page = request.app.state.tokens.page(principal, "listWorkloadAssessments", filters, cursor)
            return rollout.assessments(conn, id, repo, binding, page, limit)

    @router.get(ROLLOUT + "/assessments/{assessment}/artifact")
    def assessment_artifact(request: Request, id: UUID, repo: RepoId, workload: UUID, assessment: UUID):
        with request.app.state.db.transaction(claims(request)) as (conn, principal):
            binding = rollout.authorize(conn, principal, id, repo, workload)
            key = rollout.artifact(conn, id, repo, binding, assessment)
            token = request.app.state.tokens.issue("assessment-download", {
                "actor": principal.actor, "tenant": str(principal.tenant_id), "session": digest(principal.claims.csrf_token),
                "campaign": str(id), "repo": repo, "workload": str(workload), "assessment": str(assessment), "digest": key,
            }, 300)
        preview_artifacts.read_content(request.app.state.config, key)
        return {"digest": key, "download_url": str(request.url_for("download_assessment", token=token)),
                "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat()}

    @router.get("/dev/assessment-download/{token}")
    def download_assessment(request: Request, token: str):
        try:
            if len(token) > 4096:
                raise ValueError()
            link = request.app.state.tokens.open("assessment-download", token)
            campaign, workload, assessment = (UUID(link[key]) for key in ("campaign", "workload", "assessment"))
        except (ValueError, KeyError, TypeError):
            raise not_found() from None
        with request.app.state.db.transaction(claims(request)) as (conn, principal):
            if (link["actor"], link["tenant"], link["session"]) != (
                principal.actor, str(principal.tenant_id), digest(principal.claims.csrf_token)
            ):
                raise not_found()
            binding = rollout.authorize(conn, principal, campaign, link["repo"], workload)
            key = rollout.artifact(conn, campaign, link["repo"], binding, assessment)
            if key != link["digest"]:
                raise not_found()
        return Response(preview_artifacts.read_content(request.app.state.config, key), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{key[7:]}.json"'})

    @router.post("/v1/campaigns/{id}/snapshots", status_code=202)
    def capture_evidence(request: Request, id: UUID, payload: Payload):
        return command(request, "SnapshotRequest", payload, f"/v1/campaigns/{id}/snapshots", 202,
                       lambda c, p: campaigns.authorize_existing(c, p, id),
                       lambda c, p, row: snapshots.capture(c, p, row, payload, request.app.state.config))

    @router.get("/v1/campaigns/{id}/snapshots")
    def list_snapshots(request: Request, id: UUID, cursor: Cursor = None, limit: Limit = 50):
        with request.app.state.db.transaction(claims(request)) as (conn, principal):
            snapshots.authorize(conn, principal, id)
            page = request.app.state.tokens.page(principal, "listSnapshots", {"campaign": str(id)}, cursor)
            return snapshots.listing(conn, id, page, limit)

    @router.get("/v1/campaigns/{id}/evidence")
    def get_evidence(request: Request, id: UUID, snapshot_id: UUID | None = None, as_of: datetime | None = None):
        if as_of is not None and as_of.tzinfo is None:
            raise Problem(422, "invalid_evidence_time", "Use a timestamp with a time zone.")
        with request.app.state.db.transaction(claims(request)) as (conn, principal):
            snapshots.authorize(conn, principal, id)
            row = snapshots.get(conn, id, snapshot_id, as_of)
            if row["status"] == "signing":
                return snapshots.public_view(row)
            token = request.app.state.tokens.issue("snapshot-download", {
                "actor": principal.actor, "tenant": str(principal.tenant_id), "session": digest(principal.claims.csrf_token),
                "campaign": str(id), "snapshot": str(row["snapshot_id"]), "digest": row["payload_digest"],
            }, 300)
        return {
            **snapshots.public_view(row), "download_url": str(request.url_for("download_evidence", token=token)),
            "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(), "export_format": "dsse-json-v1",
        }

    @router.get("/v1/evidence/signing-keys")
    def signing_keys(request: Request):
        with request.app.state.db.transaction(claims(request)) as (_, principal):
            return snapshots.public_keys(request.app.state.config, principal.tenant_id)

    @router.get("/v1/evidence/downloads/{token}")
    def download_evidence(request: Request, token: str):
        try:
            if len(token) > 4096:
                raise ValueError()
            link = request.app.state.tokens.open("snapshot-download", token)
            campaign, snapshot = (UUID(link[key]) for key in ("campaign", "snapshot"))
        except (ValueError, KeyError, TypeError):
            raise not_found() from None
        with request.app.state.db.transaction(claims(request)) as (conn, principal):
            if (link["actor"], link["tenant"], link["session"]) != (
                principal.actor, str(principal.tenant_id), digest(principal.claims.csrf_token)
            ):
                raise not_found()
            snapshots.authorize(conn, principal, campaign)
            row = snapshots.get(conn, campaign, snapshot)
            if row["payload_digest"] != link["digest"] or row["status"] != "ready":
                raise not_found()
        try:
            data = read_blob(request.app.state.config.evidence_export_directory, row["artifact_ref"], max_bytes=32 * 1024 * 1024)
        except (OSError, TypeError, ValueError):
            raise Problem(503, "export_unavailable", "The signed evidence artifact is unavailable.") from None
        return Response(data, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{snapshot}.dsse.json"'})

    return router
