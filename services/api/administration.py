"""Tenant settings, repository grants, and immutable registry manifests."""

import json
from functools import cache
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from domain.commands import Problem, digest, forbidden, not_found, require_revision
from services.api.contracts import CONTRACTS
from services.api.database import audit, execute, json_value, repository


def read_settings(conn, principal):
    if principal.role not in {"admin", "campaign_owner"}:
        raise forbidden()
    row = (
        execute(conn, "SELECT revision,policy_digest,policy FROM tenant")
        .mappings()
        .one()
    )
    return {
        **row["policy"],
        "revision": row["revision"],
        "policy_digest": row["policy_digest"],
    }


def update_settings(conn, principal, payload):
    row = execute(conn, "SELECT revision,policy FROM tenant").mappings().one()
    require_revision(row["revision"], payload["expected_revision"])
    changes = {
        key: value
        for key, value in payload.items()
        if key not in {"expected_revision", "reason"}
    }
    policy = {**row["policy"], **changes}
    revision = row["revision"] + 1
    policy_digest = digest(policy)
    execute(
        conn,
        "UPDATE tenant SET policy=CAST(:policy AS jsonb),policy_digest=:digest,revision=:revision",
        policy=json_value(policy),
        digest=policy_digest,
        revision=revision,
    )
    audit(
        conn,
        principal,
        "settings.updated",
        {"revision": revision, "changes": sorted(changes), "reason": payload["reason"]},
    )
    return {**policy, "revision": revision, "policy_digest": policy_digest}


def list_repositories(conn, principal, page, limit):
    rows = execute(
        conn,
        """
        SELECT r.repo_id,r.full_name,r.owner_team,r.enabled AND i.enabled AS enabled,
               r.default_branch,r.default_build_profile,g.level AS access
        FROM repository r JOIN installation i USING (tenant_id,installation_id)
        JOIN repo_grant g USING (tenant_id,repo_id)
        WHERE g.issuer=:issuer AND g.subject=:subject AND r.repo_id>:after_repo
        ORDER BY r.repo_id LIMIT :size
        """,
        issuer=principal.claims.issuer,
        subject=principal.claims.subject,
        after_repo=page.position or 0,
        size=limit + 1,
    ).mappings()
    result = [
        {key: value for key, value in row.items() if value is not None} for row in rows
    ]
    return page.result(result, limit, lambda item: item["repo_id"])


def authorize_grants(conn, principal, repo_id, *, write):
    if principal.role != "admin" and not principal.has_access(repo_id):
        raise not_found()
    principal.require_admin(recent=write)
    repository(conn, repo_id)


def list_grants(conn, repo_id, page, limit):
    rows = execute(
        conn,
        """
        WITH grant_rows AS (
            SELECT repo_id,issuer,subject,level,
                   encode(sha256(convert_to(jsonb_build_array(issuer,subject)::text,'UTF8')),'hex') AS position
            FROM repo_grant WHERE repo_id=:repo_id
        )
        SELECT repo_id,issuer,subject,level,position FROM grant_rows
        WHERE position COLLATE "C">:after_position ORDER BY position COLLATE "C" LIMIT :size
        """,
        repo_id=repo_id,
        after_position=page.position or "",
        size=limit + 1,
    ).mappings()
    result = page.result(
        [dict(row) for row in rows], limit, lambda item: item["position"]
    )
    for item in result["items"]:
        item.pop("position")
    return result


def update_grant(conn, principal, repo_id, payload):
    issuer, subject, level = (payload[key] for key in ("issuer", "subject", "level"))
    member = execute(
        conn,
        "SELECT 1 FROM membership WHERE issuer=:issuer AND subject=:subject",
        issuer=issuer,
        subject=subject,
    ).scalar_one_or_none()
    if member is None:
        raise Problem(
            404, "member_unavailable", "The tenant membership is unavailable."
        )
    keys = {"repo_id": repo_id, "issuer": issuer, "subject": subject}
    if level == "revoke":
        updated = execute(
            conn,
            "DELETE FROM repo_grant WHERE repo_id=:repo_id AND issuer=:issuer AND subject=:subject RETURNING 1",
            **keys,
        ).scalar_one_or_none()
    else:
        updated = execute(
            conn,
            """
            INSERT INTO repo_grant (tenant_id,repo_id,issuer,subject,level)
            VALUES (:tenant_id,:repo_id,:issuer,:subject,:level)
            ON CONFLICT (tenant_id,issuer,subject,repo_id) DO UPDATE SET level=excluded.level
            WHERE repo_grant.level IS DISTINCT FROM excluded.level RETURNING 1
            """,
            tenant_id=principal.tenant_id,
            level=level,
            **keys,
        ).scalar_one_or_none()
    if updated:
        audit(
            conn,
            principal,
            "repository.grant_changed",
            {**keys, "level": level, "reason": payload["reason"]},
        )
    return {"repo_id": repo_id, "updated": bool(updated)}


@cache
def _fixture_manifest(kind):
    fixtures = json.loads((CONTRACTS / "fixtures/manifests.json").read_text())
    manifest = fixtures[kind]["valid"]
    if kind == "build-profile":
        manifest = {
            **manifest,
            "package_policy": digest(fixtures["package-policy"]["valid"]),
        }
    return manifest


def registry_manifest(row, kind):
    manifest = row["manifest"]
    if manifest is None:
        if row["manifest_ref"] != f"fixture:manifests/{kind}":
            raise Problem(
                503, "manifest_unavailable", "The registered manifest is unavailable."
            )
        manifest = _fixture_manifest(kind)
    if digest(manifest) != row["digest"]:
        raise Problem(
            503,
            "manifest_mismatch",
            "The registered manifest does not match its digest.",
        )
    return {"digest": row["digest"], "manifest": manifest}


def list_registry(conn, principal, page, limit, repo_id=None):
    if repo_id is None:
        principal.require_admin()
        rows = execute(
            conn,
            """SELECT policy_digest AS digest,manifest_ref,manifest FROM package_policy
                       WHERE policy_digest::text>:after ORDER BY policy_digest LIMIT :size""",
            after=page.position or "",
            size=limit + 1,
        ).mappings()
        kind = "package-policy"
    else:
        if not principal.has_access(repo_id):
            raise not_found()
        rows = execute(
            conn,
            """SELECT profile_digest AS digest,manifest_ref,manifest FROM build_profile
                       WHERE repo_id=:repo AND profile_digest::text>:after ORDER BY profile_digest LIMIT :size""",
            repo=repo_id,
            after=page.position or "",
            size=limit + 1,
        ).mappings()
        kind = "build-profile"
    return page.result(
        [registry_manifest(row, kind) for row in rows],
        limit,
        lambda item: item["digest"],
    )


def authorize_registry(conn, principal, repo_id=None):
    if repo_id is not None and not principal.has_access(repo_id):
        raise not_found()
    principal.require_admin(recent=True)
    if repo_id is not None:
        if not principal.has_access(repo_id, "manage"):
            raise forbidden()
        repository(conn, repo_id)


def _validate_package_mirrors(manifest):
    mirrors = {}
    for mirror in manifest["mirrors"]:
        field = "manifest.mirrors"
        try:
            uri = urlsplit(mirror["endpoint"])
            if (
                uri.scheme != "https"
                or not uri.hostname
                or uri.username is not None
                or uri.query
                or uri.fragment
                or "\\" in mirror["endpoint"]
            ):
                raise ValueError("Not an HTTPS mirror endpoint")
            _ = uri.port
        except ValueError as error:
            raise Problem(
                422,
                "invalid_mirror",
                "Use an HTTPS mirror URL without credentials or query parameters.",
                field,
            ) from error
        key = mirror["mirror_id"]
        if key in mirrors:
            raise Problem(
                422, "duplicate_mirror", "Mirror IDs must be distinct.", field
            )
        mirrors[key] = mirror["access"]

    prefixes = set()
    for route in manifest["routes"]:
        if (
            route["group_prefix"] in prefixes
            or mirrors.get(route["mirror_id"]) != route["required_access"]
        ):
            raise Problem(
                422,
                "invalid_mirror_route",
                "Use distinct prefixes and a registered mirror with matching access.",
                "manifest.routes",
            )
        prefixes.add(route["group_prefix"])
    default = manifest.get("default_public_mirror")
    if default is not None and mirrors.get(default) != "public":
        raise Problem(
            422,
            "invalid_default_mirror",
            "The default must be a registered public mirror.",
            "manifest.default_public_mirror",
        )


def _validate_profile_paths(manifest):
    for field, names in (
        ("reactor_root", [manifest["reactor_root"]]),
        ("modules", manifest["modules"]),
    ):
        for value in names:
            path = PurePosixPath(value)
            if (
                path.is_absolute()
                or ".." in path.parts
                or path.as_posix() != value
                or "\\" in value
                or ":" in value
            ):
                raise Problem(
                    422,
                    "invalid_profile_path",
                    "Use canonical paths relative to the repository.",
                    f"manifest.{field}",
                )


def register_manifest(conn, principal, payload, repo_id=None):
    key, manifest = payload["digest"], payload["manifest"]
    if digest(manifest) != key:
        raise Problem(
            422,
            "manifest_mismatch",
            "Manifest digest does not match its canonical content.",
            "digest",
        )
    args = dict(
        tenant=principal.tenant_id, key=key, ref=key, manifest=json_value(manifest)
    )
    if repo_id is None:
        _validate_package_mirrors(manifest)
        execute(
            conn,
            """INSERT INTO package_policy (tenant_id,policy_digest,manifest_ref,manifest)
            VALUES (:tenant,:key,:ref,CAST(:manifest AS jsonb)) ON CONFLICT DO NOTHING""",
            **args,
        )
    else:
        _validate_profile_paths(manifest)
        if not execute(
            conn,
            "SELECT 1 FROM package_policy WHERE policy_digest=:key",
            key=manifest["package_policy"],
        ).scalar_one_or_none():
            raise Problem(
                422, "invalid_package_policy", "Register the package policy first."
            )
        execute(
            conn,
            """INSERT INTO build_profile (tenant_id,repo_id,profile_digest,manifest_ref,manifest,package_policy_digest)
            VALUES (:tenant,:repo,:key,:ref,CAST(:manifest AS jsonb),:policy) ON CONFLICT DO NOTHING""",
            **args,
            repo=repo_id,
            policy=manifest["package_policy"],
        )
        for module in manifest["modules"]:
            execute(
                conn,
                """INSERT INTO build_profile_module (tenant_id,repo_id,profile_digest,module_name)
                VALUES (:tenant,:repo,:key,:module) ON CONFLICT DO NOTHING""",
                tenant=principal.tenant_id,
                repo=repo_id,
                key=key,
                module=module,
            )
        if payload.get("make_default"):
            execute(
                conn,
                "UPDATE repository SET default_build_profile=:key WHERE repo_id=:repo",
                key=key,
                repo=repo_id,
            )
    audit(conn, principal, "registry.registered", {"digest": key, "repo_id": repo_id})
    return {"digest": key, "manifest": manifest}
