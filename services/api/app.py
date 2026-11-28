"""HTTP entry point for the Graft campaign API."""

import hmac
import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException

from domain.commands import Problem, digest, not_found
from services.api import administration, campaigns, inventory, preview_artifacts
from services.api.cloudward import router as cloudward_router
from services.api.config import Config
from services.api.contracts import validate_request
from services.api.database import Database, record_command
from services.api.directory import Directory
from services.api.fixtures import DEV_IDENTITIES, FIXTURE_ISSUER
from services.api.reporting import EvidenceDatabase
from services.api.session import COOKIE_NAME, SESSION_TTL, Tokens

logger = logging.getLogger(__name__)
MAX_BODY_BYTES = 1024 * 1024
MAX_SAFE_INTEGER = 9007199254740991
RepoId = Annotated[int, Path(ge=1, le=MAX_SAFE_INTEGER)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(min_length=1, max_length=512)]
EvidenceStatus = Literal[
    "unknown", "pending", "partial", "fixed", "regressed", "unaffected"
]


class DevLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fixture: Literal["owner", "maintainer", "viewer", "admin", "other-owner", "other-admin", "shared-admin"]


def _problem(request, status, code, message, field=None):
    body = {"code": code, "message": message, "request_id": request.state.request_id}
    if field:
        body["field"] = field
    return JSONResponse(body, status_code=status)


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON object key")
    return result


def _nonfinite(_value):
    raise ValueError("Non-finite JSON number")


def _validate_text(value):
    if isinstance(value, str):
        value.encode("utf-8")
        if "\0" in value:
            raise ValueError("NUL is not supported")
    elif isinstance(value, list):
        for child in value:
            _validate_text(child)
    elif isinstance(value, dict):
        for key, child in value.items():
            _validate_text(key)
            _validate_text(child)


async def request_document(request: Request):
    if (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
        != "application/json"
    ):
        raise Problem(
            415, "unsupported_media_type", "Send the command as application/json."
        )
    body = bytearray()
    async for chunk in request.stream():
        if len(chunk) > MAX_BODY_BYTES - len(body):
            raise Problem(
                413, "body_too_large", "The command exceeds the maximum request size."
            )
        body.extend(chunk)
    try:
        payload = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=_nonfinite,
        )
        _validate_text(payload)
        return payload
    except (ValueError, UnicodeError, RecursionError) as error:
        raise Problem(
            400, "invalid_json", "Send a valid UTF-8 JSON document."
        ) from error


Payload = Annotated[object, Depends(request_document)]


def _development_origin(request, *, write=False):
    url = request.url
    allowed = {"localhost", "127.0.0.1", "::1"}
    if request.app.state.allow_test_host:
        allowed.add("testserver")
    try:
        if url.hostname not in allowed:
            raise ValueError("Host is outside the local fixture")
        origin = request.headers.get("Origin") if write else None
        if origin is not None:
            parsed = urlsplit(origin)
            default_port = 443 if url.scheme == "https" else 80
            if (
                (parsed.scheme, parsed.hostname, parsed.port or default_port)
                != (
                    url.scheme,
                    url.hostname,
                    url.port or default_port,
                )
                or parsed.path
                or parsed.query
                or parsed.fragment
                or parsed.username is not None
            ):
                raise ValueError("Origin differs from the local fixture")
        if write and request.headers.get("Sec-Fetch-Site") == "cross-site":
            raise ValueError("Cross-site fixture request")
    except ValueError as error:
        raise Problem(
            403, "fixture_origin_denied", "Use the local development origin."
        ) from error


def _claims(request, *, write=False):
    if request.app.state.config.identity_mode == "disabled":
        raise Problem(401, "unauthenticated", "Sign in to continue.")
    if request.app.state.config.identity_mode == "development":
        _development_origin(request, write=write)
    claims = request.app.state.tokens.authenticate(request.cookies.get(COOKIE_NAME))
    if write:
        token = request.headers.get("X-CSRF-Token", "").encode("utf-8")
        if not hmac.compare_digest(token, claims.csrf_token.encode("utf-8")):
            raise Problem(403, "csrf_failed", "A valid session CSRF token is required.")
    return claims


def _idempotency_key(request):
    key = request.headers.get("Idempotency-Key")
    if key is None or not key.strip() or len(key) > 512:
        raise Problem(
            400,
            "invalid_idempotency_key",
            "Supply a valid Idempotency-Key header.",
            "Idempotency-Key",
        )
    return key


def _command(request, schema_name, payload, route, status, authorize, run):
    claims = _claims(request, write=True)
    key = _idempotency_key(request)
    validate_request(schema_name, payload)
    with request.app.state.db.transaction(claims, write=True) as (conn, principal):
        authorized = authorize(conn, principal)
        status, response = record_command(
            conn,
            principal,
            key,
            request.method,
            route,
            payload,
            status,
            lambda: run(conn, principal, authorized),
        )
    return JSONResponse(response, status_code=status)


def create_app(config: Config | None = None):
    @asynccontextmanager
    async def lifespan(app):
        settings = config if config is not None else Config.from_env()
        app.state.config = settings
        app.state.allow_test_host = config is not None
        directory = Directory(settings.directory_guard_database_url.get_secret_value(), settings.cell_id)
        app.state.db = Database(settings, directory)
        app.state.reporter_db = EvidenceDatabase("graft_reporter", settings.reporter_database_url.get_secret_value(), directory)
        app.state.attester_db = EvidenceDatabase("graft_attester", settings.attester_database_url.get_secret_value(), directory)
        app.state.tokens = Tokens(settings.session_secret.get_secret_value(),app.state.db,settings.identity_mode)
        try:
            app.state.db.verify_runtime_role()
            yield
        finally:
            app.state.reporter_db.close()
            app.state.attester_db.close()
            app.state.db.engine.dispose()
            directory.close()

    app = FastAPI(
        title="Graft",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.include_router(cloudward_router)

    @app.middleware("http")
    async def attach_request_identity(request, call_next):
        request.state.request_id = str(uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(Problem)
    async def problem_response(request, error):
        return _problem(request, error.status, error.code, error.message, error.field)

    @app.exception_handler(RequestValidationError)
    async def validation_response(request, error):
        location = ".".join(map(str, error.errors()[0]["loc"]))
        return _problem(
            request,
            422,
            "invalid_request",
            "The value does not match the API contract.",
            location[:512],
        )

    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        return _problem(
            request, error.status_code, "http_error", str(error.detail)[:512]
        )

    @app.exception_handler(DBAPIError)
    async def database_error(request, error):
        logger.error(
            "Database request failed request_id=%s sqlstate=%s",
            request.state.request_id,
            getattr(error.orig, "sqlstate", None),
        )
        return _problem(
            request,
            503,
            "database_unavailable",
            "The database could not complete the request.",
        )

    @app.get("/healthz")
    def health(request: Request):
        request.app.state.db.verify_runtime_role()
        return {"ok": True}

    @app.post("/dev/session")
    def dev_session(request: Request, payload: Payload):
        if request.app.state.config.identity_mode != "development":
            raise Problem(404, "not_found", "The resource is unavailable.")
        _development_origin(request, write=True)
        try:
            selection = DevLogin.model_validate(payload)
        except ValidationError as error:
            raise Problem(
                422,
                "invalid_request",
                "Choose a known development identity.",
                "fixture",
            ) from error
        tenant_id, subject, _role = DEV_IDENTITIES[selection.fixture]
        from services.api import identity
        old=None
        try: old=identity.sid_from(request.app.state.tokens,request.cookies.get(COOKIE_NAME))
        except Problem: pass
        token=identity.create_session(request.app.state.db,request.app.state.tokens,FIXTURE_ISSUER,subject,tenant_id,"development",old)
        claims=request.app.state.tokens.authenticate(token)
        with request.app.state.db.transaction(claims) as (_conn, principal):
            response = JSONResponse(principal.to_session())
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=SESSION_TTL,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="lax",
        )
        return response

    @app.get("/v1/session")
    def read_session(request: Request):
        with request.app.state.db.transaction(_claims(request)) as (_conn, principal):
            return principal.to_session()

    @app.get("/v1/settings")
    def read_settings(request: Request):
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            return administration.read_settings(conn, principal)

    @app.patch("/v1/settings")
    def update_settings(request: Request, payload: Payload):
        return _command(
            request,
            "UpdateSettings",
            payload,
            "/v1/settings",
            200,
            lambda _conn, principal: principal.require_admin(recent=True),
            lambda conn, principal, _: administration.update_settings(
                conn, principal, payload
            ),
        )

    @app.get("/v1/repositories")
    def list_repositories(request: Request, cursor: Cursor = None, limit: Limit = 50):
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            page = request.app.state.tokens.page(
                principal, "listRepositories", {}, cursor
            )
            return administration.list_repositories(conn, principal, page, limit)

    @app.get("/v1/repositories/{repo}/grants")
    def list_grants(
        request: Request, repo: RepoId, cursor: Cursor = None, limit: Limit = 50
    ):
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            administration.authorize_grants(conn, principal, repo, write=False)
            page = request.app.state.tokens.page(
                principal, "listGrants", {"repo": repo}, cursor
            )
            return administration.list_grants(conn, repo, page, limit)

    @app.put("/v1/repositories/{repo}/grants")
    def update_grant(request: Request, repo: RepoId, payload: Payload):
        return _command(
            request,
            "GrantUpdate",
            payload,
            f"/v1/repositories/{repo}/grants",
            200,
            lambda conn, principal: administration.authorize_grants(
                conn, principal, repo, write=True
            ),
            lambda conn, principal, _: administration.update_grant(
                conn, principal, repo, payload
            ),
        )

    @app.get("/v1/campaigns")
    def list_campaigns(request: Request, cursor: Cursor = None, limit: Limit = 50):
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            page = request.app.state.tokens.page(principal, "listCampaigns", {}, cursor)
            return campaigns.list_campaigns(conn, principal, page, limit)

    @app.post("/v1/campaigns", status_code=201)
    def create_campaign(request: Request, payload: Payload):
        return _command(
            request,
            "CreateCampaign",
            payload,
            "/v1/campaigns",
            201,
            lambda conn, principal: campaigns.authorize_selection(
                conn, principal, payload
            ),
            lambda conn, principal, _: campaigns.save_draft(conn, principal, payload),
        )

    @app.get("/v1/campaigns/{id}")
    def read_campaign(request: Request, id: UUID):
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            return campaigns.read_campaign(conn, principal, id)

    @app.patch("/v1/campaigns/{id}")
    def update_draft(request: Request, id: UUID, payload: Payload):
        def authorize(conn, principal):
            current = campaigns.authorize_existing(conn, principal, id)
            campaigns.authorize_selection(conn, principal, payload)
            return current

        return _command(
            request,
            "UpdateDraft",
            payload,
            f"/v1/campaigns/{id}",
            200,
            authorize,
            lambda conn, principal, current: campaigns.save_draft(
                conn, principal, payload, current
            ),
        )

    @app.post("/v1/campaigns/{id}/actions")
    def change_campaign(request: Request, id: UUID, payload: Payload):
        from services.api import workflow
        return _command(request,"Actions",payload,f"/v1/campaigns/{id}/actions",200,
                        lambda c,p:campaigns.authorize_existing(c,p,id),
                        lambda c,p,row:workflow.action(c,p,row,payload,request.app.state.config))

    @app.get("/v1/campaigns/{id}/targets")
    def list_targets(
        request: Request,
        id: UUID,
        cursor: Cursor = None,
        limit: Limit = 50,
        repo_id: Annotated[int | None, Query(ge=1, le=MAX_SAFE_INTEGER)] = None,
        environment: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
        status: EvidenceStatus | None = None,
    ):
        filters = {"repo_id": repo_id, "environment": environment, "status": status}
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            page = request.app.state.tokens.page(
                principal, "listTargets", {"id": str(id), **filters}, cursor
            )
            return campaigns.list_targets(conn, principal, id, page, limit, filters)

    @app.get("/v1/package-policies")
    def list_package_policies(
        request: Request, cursor: Cursor = None, limit: Limit = 50
    ):
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            page = request.app.state.tokens.page(
                principal, "listPackagePolicies", {}, cursor
            )
            return administration.list_registry(conn, principal, page, limit)

    @app.post("/v1/package-policies", status_code=201)
    def register_package_policy(request: Request, payload: Payload):
        return _command(
            request,
            "PackagePolicy",
            payload,
            "/v1/package-policies",
            201,
            lambda conn, principal: principal.require_admin(recent=True),
            lambda conn, principal, _: administration.register_manifest(
                conn, principal, payload
            ),
        )

    @app.get("/v1/repositories/{repo}/build-profiles")
    def list_build_profiles(
        request: Request, repo: RepoId, cursor: Cursor = None, limit: Limit = 50
    ):
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            page = request.app.state.tokens.page(
                principal, "listBuildProfiles", {"repo": repo}, cursor
            )
            return administration.list_registry(conn, principal, page, limit, repo)

    @app.post("/v1/repositories/{repo}/build-profiles", status_code=201)
    def register_build_profile(request: Request, repo: RepoId, payload: Payload):
        return _command(
            request,
            "RegisterBuildProfile",
            payload,
            f"/v1/repositories/{repo}/build-profiles",
            201,
            lambda conn, principal: administration.authorize_registry(
                conn, principal, repo
            ),
            lambda conn, principal, _: administration.register_manifest(
                conn, principal, payload, repo
            ),
        )

    @app.get("/v1/campaigns/{id}/preview/fix-criteria")
    def read_preview_fix_criteria(request: Request, id: UUID):
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            campaigns.visible_summary(conn, principal, id)
            row = campaigns._campaign(conn, id)
            if not principal.has_access(
                row["seed_repo_id"]
            ) or not campaigns._can_read_all_targets(conn, principal, id):
                raise not_found()
            if not row["preview_ready"]:
                raise Problem(409, "preview_unresolved", "Preview is not ready.")
            return {
                "preview_digest": row["preview_digest"],
                "evaluator_bundle": row["preview_evaluator_bundle"],
                "fix_criteria": row["fix_criteria"],
            }

    @app.get("/v1/repositories/{repo}/pull-requests/{pr}/seed")
    def read_seed(request: Request, repo: RepoId, pr: RepoId):
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            return inventory.read_seed(
                conn, principal, repo, pr, request.app.state.config
            )

    @app.get("/v1/workloads")
    def list_workloads(
        request: Request,
        cursor: Cursor = None,
        limit: Limit = 50,
        state: Literal["active", "retired", "all"] = "active",
    ):
        with request.app.state.db.transaction(_claims(request)) as (conn, principal):
            page = request.app.state.tokens.page(
                principal, "listWorkloads", {"state": state}, cursor
            )
            return inventory.list_workloads(conn, principal, page, limit, state)

    @app.post("/v1/workloads", status_code=201)
    def register_workload(request: Request, payload: Payload):
        return _command(
            request,
            "WorkloadRegistration",
            payload,
            "/v1/workloads",
            201,
            lambda conn, p: inventory.authorize_repo(conn, p, payload["repo_id"]),
            lambda conn, p, _: inventory.register(conn, p, payload),
        )

    @app.patch("/v1/workloads/{id}")
    def update_workload(request: Request, id: UUID, payload: Payload):
        return _command(
            request,
            "UpdateWorkload",
            payload,
            f"/v1/workloads/{id}",
            200,
            lambda conn, p: inventory.authorize_workload(conn, p, id),
            lambda conn, p, row: inventory.change_workload(conn, p, row, payload),
        )

    @app.post("/v1/workloads/{id}/retirement")
    def retire_workload(request: Request, id: UUID, payload: Payload):
        return _command(
            request,
            "RetireWorkload",
            payload,
            f"/v1/workloads/{id}/retirement",
            200,
            lambda conn, p: inventory.authorize_workload(conn, p, id),
            lambda conn, p, row: inventory.change_workload(
                conn, p, row, payload, retire=True
            ),
        )

    @app.get("/v1/campaigns/{id}/targets/{repo}/preview-artifacts/{kind}")
    def get_preview_artifact(
        request: Request,
        id: UUID,
        repo: RepoId,
        kind: Literal["index", "failure_report"],
        preview_digest: Annotated[str, Query(pattern="^sha256:[0-9a-f]{64}$")],
    ):
        with request.app.state.db.transaction(_claims(request)) as (conn, p):
            key = preview_artifacts.resolve(conn, p, id, repo, kind, preview_digest)
            token = request.app.state.tokens.issue(
                "preview-download",
                dict(
                    actor=p.actor,
                    tenant=str(p.tenant_id),
                    session=digest(p.claims.csrf_token),
                    campaign=str(id),
                    repo=repo,
                    kind=kind,
                    preview=preview_digest,
                    digest=key,
                ),
                300,
            )
        preview_artifacts.read_content(request.app.state.config, key)
        return {
            "digest": key,
            "download_url": str(
                request.url_for("download_preview_artifact", token=token)
            ),
            "expires_at": (datetime.now(UTC) + timedelta(seconds=300)).isoformat(),
        }

    @app.get("/dev/preview-download/{token}")
    def download_preview_artifact(request: Request, token: str):
        try:
            if len(token) > 4096:
                raise ValueError()
            link = request.app.state.tokens.open("preview-download", token)
        except (ValueError, KeyError, TypeError):
            raise not_found()
        with request.app.state.db.transaction(_claims(request)) as (conn, p):
            if (
                link.get("actor") != p.actor
                or link.get("tenant") != str(p.tenant_id)
                or link.get("session") != digest(p.claims.csrf_token)
            ):
                raise not_found()
            key = preview_artifacts.resolve(
                conn,
                p,
                UUID(link["campaign"]),
                link["repo"],
                link["kind"],
                link["preview"],
            )
            if key != link["digest"]:
                raise not_found()
        data = preview_artifacts.read_content(request.app.state.config, key)
        return Response(
            data,
            media_type="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="' + key[7:] + '.json"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    from services.api.week5_routes import routes as workflow_routes
    app.include_router(workflow_routes(_claims,_command,Payload,_idempotency_key))
    from services.api.evidence_routes import routes as evidence_routes
    app.include_router(evidence_routes(Payload, _command, _claims))
    from services.api import offboarding

    @app.post("/v1/tenant/offboarding", status_code=202)
    def request_offboarding(request: Request, payload: Payload):
        return _command(request, "Reason", payload, "/v1/tenant/offboarding", 202,
                        lambda _, p: offboarding.authorize(request.app.state.config, p),
                        lambda c, p, _: offboarding.request(c, p, payload))

    from services.api.week4_routes import routes
    app.include_router(routes(_claims,_command,Payload,_development_origin))
    return app


app = create_app()
