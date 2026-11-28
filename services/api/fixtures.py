"""Explicitly local identities, repository inventory, and signed approvals."""

import json
from pathlib import Path
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import rfc8785

from domain.commands import digest
from services.api.contracts import CONTRACTS
from services.api.database import execute, json_value

FIXTURE_ISSUER = "https://identity.graft.example.invalid"
PRIMARY_TENANT = UUID("10000000-0000-4000-8000-000000000001")
OTHER_TENANT = UUID("10000000-0000-4000-8000-000000000002")
ORDERS_WORKLOAD = UUID("10000000-0000-4000-8000-000000000201")

DEV_IDENTITIES = {
    "owner": (PRIMARY_TENANT, "campaign-owner", "campaign_owner"),
    "maintainer": (PRIMARY_TENANT, "orders-maintainer", "maintainer"),
    "viewer": (PRIMARY_TENANT, "orders-viewer", "viewer"),
    "admin": (PRIMARY_TENANT, "tenant-admin", "admin"),
    "other-owner": (OTHER_TENANT, "other-owner", "campaign_owner"),
    "other-admin": (OTHER_TENANT, "other-admin", "admin"),
    "shared-admin": (PRIMARY_TENANT, "shared-admin", "admin"),
}

POLICY = {
    "max_concurrent_builds": 5,
    "source_retention_days": 7,
    "evidence_retention_days": 90,
    "training_consent": False,
    "partial_publication_enabled": False,
    "max_changed_files": 20,
    "max_open_drafts_per_repo": 2,
    "max_open_drafts_per_team": 10,
}


def seed_fixtures(conn):
    fixtures = json.loads((CONTRACTS / "fixtures/manifests.json").read_text())
    bundle_path = Path(__file__).with_name("fixture-data") / "signed-bundles.json"
    signed = json.loads(bundle_path.read_text())
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(signed["public_key"]))
    for bundle in signed["bundles"]:
        key.verify(bytes.fromhex(bundle["signature"]), rfc8785.dumps(bundle["manifest"]))

    package_policy = fixtures["package-policy"]["valid"]
    package_digest = digest(package_policy)
    profile = {**fixtures["build-profile"]["valid"], "package_policy": package_digest}
    profile_digest = digest(profile)
    conn.exec_driver_sql("SET LOCAL search_path TO graft, pg_catalog, pg_temp")

    for tenant_id, name, installation_id, repos in (
        (PRIMARY_TENANT, "Graft Demo", 101, ((101, "billing"), (102, "orders"), (103, "search"), (104, "reporting"), (105, "archive"))),
        (OTHER_TENANT, "Graft Other", 201, ((201, "private"),)),
    ):
        execute(conn, "SELECT set_config('graft.tenant_id', :tenant_id, true)", tenant_id=str(tenant_id))
        created = execute(
            conn,
            """
            INSERT INTO tenant (tenant_id,name,policy,policy_digest)
            VALUES (:tenant_id,:name,CAST(:policy AS jsonb),:digest)
            ON CONFLICT DO NOTHING RETURNING tenant_id
            """,
            tenant_id=tenant_id, name=name, policy=json_value(POLICY), digest=digest(POLICY),
        ).scalar_one_or_none()
        if created is None:
            # Extend existing *development* fixtures without resetting revoked grants.
            for fixture_tenant,subject,role in DEV_IDENTITIES.values():
                if subject not in ("shared-admin","other-admin") or (subject!="shared-admin" and fixture_tenant!=tenant_id):
                    continue
                new=execute(conn,"""INSERT INTO membership(tenant_id,issuer,subject,role)
                    VALUES (:t,:issuer,:subject,:role) ON CONFLICT DO NOTHING RETURNING 1""",
                    t=tenant_id,issuer=FIXTURE_ISSUER,subject=subject,role=role).scalar_one_or_none()
                if new:
                    execute(conn,"""INSERT INTO repo_grant(tenant_id,issuer,subject,repo_id,level)
                        SELECT tenant_id,:issuer,:subject,repo_id,'manage' FROM repository WHERE tenant_id=:t
                        ON CONFLICT DO NOTHING""",issuer=FIXTURE_ISSUER,subject=subject,t=tenant_id)
            execute(conn,"""INSERT INTO graft_internal.installation_route(installation_id,tenant_id,account_id)
                SELECT installation_id,tenant_id,account_id FROM installation WHERE tenant_id=:t AND installation_id=:id AND account_id=:id
                ON CONFLICT DO NOTHING""",t=tenant_id,id=installation_id)
            continue

        execute(
            conn, "INSERT INTO installation (tenant_id,installation_id,account_id) VALUES (:tenant,:id,:id)",
            tenant=tenant_id, id=installation_id,
        )
        execute(conn,"INSERT INTO graft_internal.installation_route VALUES (:id,:t,:id) ON CONFLICT DO NOTHING",id=installation_id,t=tenant_id)
        execute(
            conn, "INSERT INTO package_policy (tenant_id,policy_digest,manifest_ref) VALUES (:tenant,:digest,:ref)",
            tenant=tenant_id, digest=package_digest, ref="fixture:manifests/package-policy",
        )

        for repo_id, slug in repos:
            execute(
                conn,
                """
                INSERT INTO repository (tenant_id,repo_id,installation_id,full_name,owner_team)
                VALUES (:tenant,:repo,:installation,:name,:team)
                """,
                tenant=tenant_id, repo=repo_id, installation=installation_id,
                name=f"{name.lower().replace(' ', '-')}/{slug}", team=slug,
            )
            execute(
                conn,
                """
                INSERT INTO build_profile (tenant_id,repo_id,profile_digest,manifest_ref,package_policy_digest)
                VALUES (:tenant,:repo,:profile,:ref,:policy)
                """,
                tenant=tenant_id, repo=repo_id, profile=profile_digest,
                ref="fixture:manifests/build-profile", policy=package_digest,
            )
            for module in profile["modules"]:
                execute(
                    conn,
                    """
                    INSERT INTO build_profile_module (tenant_id,repo_id,profile_digest,module_name)
                    VALUES (:tenant,:repo,:profile,:module)
                    """,
                    tenant=tenant_id, repo=repo_id, profile=profile_digest, module=module,
                )
            execute(conn, "UPDATE repository SET default_build_profile=:profile WHERE repo_id=:repo",
                    profile=profile_digest, repo=repo_id)

        for fixture_tenant, subject, role in DEV_IDENTITIES.values():
            if fixture_tenant != tenant_id and subject != "shared-admin":
                continue
            execute(
                conn, "INSERT INTO membership (tenant_id,issuer,subject,role) VALUES (:tenant,:issuer,:subject,:role)",
                tenant=tenant_id, issuer=FIXTURE_ISSUER, subject=subject, role=role,
            )
            for repo_id, _ in repos:
                if role in {"maintainer", "viewer"} and repo_id != 102:
                    continue
                level = {"maintainer": "review", "viewer": "read"}.get(role, "manage")
                execute(
                    conn,
                    """
                    INSERT INTO repo_grant (tenant_id,issuer,subject,repo_id,level)
                    VALUES (:tenant,:issuer,:subject,:repo,:level)
                    """,
                    tenant=tenant_id, issuer=FIXTURE_ISSUER, subject=subject, repo=repo_id, level=level,
                )

        for bundle in signed["bundles"]:
            manifest = bundle["manifest"]
            purpose = manifest["purpose"]
            execute(
                conn,
                """
                INSERT INTO bundle_approval (tenant_id,purpose,bundle_digest,signature_ref,evaluation_ref,manifest_ref,operation_families)
                VALUES (:tenant,:purpose,:digest,:signature,:evaluation,:manifest,:families)
                """,
                tenant=tenant_id, purpose=purpose, digest=digest(manifest),
                signature=f"fixture:signed-bundles/{purpose}/signature",
                evaluation=f"fixture:signed-bundles/{purpose}/evaluation",
                manifest=f"fixture:signed-bundles/{purpose}/manifest", families=manifest["operation_families"],
            )

        if tenant_id == PRIMARY_TENANT:
            execute(
                conn,
                """
                INSERT INTO workload (tenant_id,workload_id,repo_id,service_name,environment,reporter_identity,
                    reporter_issuer,max_evidence_age,build_module,build_profile_digest)
                VALUES (:tenant,:workload,102,'orders-primary','production','demo-orders',:issuer,
                    interval '10 minutes','billing',:profile)
                """,
                tenant=tenant_id, workload=ORDERS_WORKLOAD, issuer=FIXTURE_ISSUER, profile=profile_digest,
            )
