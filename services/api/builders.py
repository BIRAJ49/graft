"""Repository-scoped builder administration and signed subject intake."""

import json
from uuid import UUID, uuid4

import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from domain import dsse
from domain.artifacts import sha
from domain.commands import Problem, digest, not_found
from services.api import inventory
from services.api.database import audit, execute, json_value, repository
from services.api.reporting import queue_projection
from services.worker.replay import validate_manifest

PAYLOAD_TYPE = "application/vnd.in-toto+json"
FIELDS = """builder_id,repo_id,CASE WHEN revoked_at IS NULL THEN 'trusted' ELSE 'revoked' END AS state"""


def key_ids(configured):
    return sorted(sha(bytes.fromhex(raw)) for raw in configured.public_keys)


def configured_policy(settings, tenant, repo, policy_digest):
    for item in settings.builder_trust:
        if item.tenant_id == tenant and item.repo_id == repo and digest(item.policy) == policy_digest:
            try:
                validate_manifest(item.policy, "builder-trust-policy")
            except ValueError:
                break
            return item
    raise Problem(409, "builder_policy_unavailable", "Configure this repository's immutable trust policy first.")


def listing(conn, principal, page, limit):
    rows = execute(conn, f"""
        SELECT {FIELDS} FROM trusted_builder
        WHERE repo_id=ANY(CAST(:repos AS bigint[]))
          AND (CAST(:after AS uuid) IS NULL OR builder_id>:after)
        ORDER BY builder_id LIMIT :size
    """, repos=list(principal.grants), after=page.position, size=limit + 1).mappings()
    return page.result([inventory.clean(row) for row in rows], limit, lambda item: item["builder_id"])


def register(conn, principal, body, config):
    repo = repository(conn, body["repo_id"])
    configured = configured_policy(config, principal.tenant_id, body["repo_id"], body["trust_policy_digest"])
    policy = configured.policy
    if (not repo["available"] or policy["issuer"] != body["issuer"] or policy["subject"] != body["subject"]
        or policy["source_repository"].casefold() != ("https://github.com/" + repo["full_name"]).casefold()
        or not any(a.tenant_id == principal.tenant_id and a.issuer == policy["issuer"] and a.audience == policy["audience"]
                   for a in config.evidence_authorities)):
        raise Problem(422, "builder_binding_mismatch", "The configured policy does not match the builder or repository.")
    profile = execute(conn, """
        SELECT 1 FROM build_profile_module WHERE repo_id=:repo AND profile_digest=:profile AND module_name=:module
    """, repo=body["repo_id"], profile=policy["build_profile"], module=policy["module"]).scalar_one_or_none()
    if profile is None:
        raise Problem(422, "builder_profile_unavailable", "Register the qualified module and build profile first.")
    builder = uuid4()
    row = execute(conn, f"""
        INSERT INTO trusted_builder(tenant_id,repo_id,builder_id,issuer,subject,trust_policy_digest,signing_keys)
        VALUES (:t,:repo,:builder,:issuer,:subject,:policy,:keys) RETURNING {FIELDS}
    """, t=principal.tenant_id, repo=body["repo_id"], builder=builder, issuer=body["issuer"], subject=body["subject"],
        policy=body["trust_policy_digest"], keys=key_ids(configured)).mappings().one()
    audit(conn, principal, "builder.registered", {"builder_id": str(builder), "reason": body["reason"]})
    return inventory.clean(row)


def authorize_revoke(conn, principal, builder):
    repo = execute(conn, "SELECT repo_id FROM trusted_builder WHERE builder_id=:builder", builder=builder).scalar_one_or_none()
    if repo is None:
        raise not_found()
    inventory.authorize_repo(conn, principal, repo)
    return repo


def revoke(conn, principal, builder, repo, body):
    updated = execute(conn, f"""
        UPDATE trusted_builder SET revoked_at=now()
        WHERE builder_id=:builder AND repo_id=:repo AND revoked_at IS NULL RETURNING {FIELDS}
    """, builder=builder, repo=repo).mappings().one_or_none()
    if updated is not None:
        audit(conn, principal, "builder.revoked", {"builder_id": str(builder), "reason": body["reason"]})
        queue_projection(conn, principal.tenant_id, f"builder-revoked:{builder}", repo_id=repo)
        return inventory.clean(updated)
    return {"builder_id": str(builder), "repo_id": repo, "state": "revoked"}


def verify_build(envelope, policy, raw_keys, registered_keys):
    key_id = envelope["signatures"][0]["keyid"]
    for raw in raw_keys:
        public = bytes.fromhex(raw)
        if sha(public) == key_id and key_id in registered_keys:
            break
    else:
        raise ValueError("Unregistered signing key")
    payload = dsse.verify(envelope, PAYLOAD_TYPE, Ed25519PublicKey.from_public_bytes(public))
    statement = json.loads(payload)
    if rfc8785.dumps(statement) != payload:
        raise ValueError("The signed statement must use canonical JSON")
    validate_manifest(statement, "maven-oci-build")
    predicate = statement["predicate"]
    build = predicate["buildDefinition"]
    params = build["externalParameters"]
    materials = {item["name"]: item for item in build["resolvedDependencies"]}
    ref = params["ref"]
    if (predicate["runDetails"]["builder"]["id"] != policy["slsa_builder_id"]
        or build["buildType"] != policy["build_type"]
        or params["repository"] != policy["source_repository"]
        or materials["source"]["uri"].removeprefix("git+") != policy["source_repository"]
        or params.get("workflow_path") != policy["workflow_path"]
        or params["module"] != policy["module"]
        or params["build_profile"] != policy["build_profile"]
        or not any(ref == allowed or (allowed.endswith("/") and ref.startswith(allowed))
                   for allowed in policy["allowed_ref_prefixes"])):
        raise ValueError("The signed build does not match its registered policy")
    return {
        "artifact": "sha256:" + statement["subject"][0]["digest"]["sha256"],
        "source": materials["source"]["digest"]["gitCommit"],
        "tree": build["internalParameters"]["build_tree_sha"],
        "package": "sha256:" + materials["maven-output"]["digest"]["sha256"],
        "dependencies": "sha256:" + materials["resolved-dependencies"]["digest"]["sha256"],
    }


def record(conn, identity, body, config):
    builder = UUID(body["builder_id"])
    repo = body["repo_id"]
    registration = execute(conn, """
        SELECT * FROM lock_attestation_builder(:builder,:repo)
    """, builder=builder, repo=repo).mappings().one_or_none()
    if registration is None or (registration["issuer"], registration["subject"]) != (identity.issuer, identity.subject):
        raise not_found()
    configured = configured_policy(config, identity.tenant_id, repo, registration["trust_policy_digest"])
    policy = configured.policy
    if identity.audience != policy["audience"]:
        raise not_found()
    envelope = body["envelope"]
    try:
        proof = verify_build(envelope, policy, configured.public_keys, registration["signing_keys"])
    except (ValueError, KeyError, TypeError, InvalidSignature, RecursionError):
        raise Problem(422, "invalid_build_attestation", "Check the signature, provenance and registered build policy.") from None
    envelope_digest = digest(envelope)
    reference = digest({"builder_id": str(builder), "envelope": envelope_digest})
    inserted = execute(conn, """
        INSERT INTO build_attestation(tenant_id,repo_id,attestation_ref,builder_id,artifact_digest,built_sha,
            build_profile,module_name,envelope_digest,packaged_output_digest,dependency_manifest,build_tree_sha,envelope)
        VALUES (:t,:repo,:ref,:builder,:artifact,:source,:profile,:module,:digest,:package,:dependencies,:tree,CAST(:envelope AS jsonb))
        ON CONFLICT (tenant_id,repo_id,attestation_ref) DO NOTHING
    """, t=identity.tenant_id, repo=repo, ref=reference, builder=builder, profile=policy["build_profile"],
        module=policy["module"], digest=envelope_digest, envelope=json_value(envelope), **proof).rowcount
    if inserted:
        execute(conn, """
            INSERT INTO work_item(tenant_id,job_id,operation_key,kind,job_class,priority,payload,state)
            VALUES (:t,:job,:key,'assess_build','evidence',40,CAST(:payload AS jsonb),'queued')
        """, t=identity.tenant_id, job=uuid4(), key=f"attestation:{repo}:{reference}",
            payload=json_value({"repo_id": repo, "attestation_ref": reference}))
    return (201 if inserted else 200), {
        "envelope_digest": envelope_digest,
        "subjects": [{"artifact_digest": proof["artifact"], "attestation_ref": reference}],
        "replayed": not bool(inserted),
    }
