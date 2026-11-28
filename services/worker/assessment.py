"""Assess enrolled Maven-to-OCI fixture packages against sealed campaign inputs."""

import json
import tarfile
from uuid import uuid5, NAMESPACE_URL

from services.api.database import execute
from services.worker.replay import read_object, store, validate_manifest
from services.worker.staging import inspect_image


def recorded_outcome(root, build, scope):
    if build["repo_id"] != 102 or build["module_name"] != "billing" or scope["library_coordinate"] != "example:client":
        return "unknown"
    try:
        # The replay result is an operator-enrolled development fixture.
        result = json.loads((root / "result.json").read_text())
        target = next(item for item in result["targets"] if item["repo_id"] == 102)
        if result["profile"] != build["build_profile"] or scope["target_version"] != "4.2.1":
            return "unknown"
        files = inspect_image(root, build["artifact_digest"])
        manifest = read_object(root, build["dependency_manifest"])
        validate_manifest(manifest, "resolved-dependencies")
        if (build["build_tree_sha"] != manifest["build_tree_sha"]
            or build["build_profile"] != manifest["build_profile"]
            or files["app/billing.jar"] != build["packaged_output_digest"]):
            return "unknown"
        for label, version, outcome in (("base", "4.2.0", "absent"), ("transferred", "4.2.1", "present")):
            enrolled = target["builds"][label]
            if (
                enrolled["dependency_manifest"] != build["dependency_manifest"]
                or enrolled["packaged_output"] != build["packaged_output_digest"]
                or enrolled["runtime_client"] != files["app/client.jar"]
                or enrolled["tree"] != build["build_tree_sha"]
            ):
                continue
            if outcome == "absent" and target["base_sha"] != build["built_sha"]:
                return "unknown"
            if outcome == "present":
                if scope["merge_sha"] != build["built_sha"] or not scope["merge_proof"] or not scope["input_manifest"]:
                    return "unknown"
                proof = read_object(root, scope["merge_proof"])
                inputs = read_object(root, scope["input_manifest"])
                if (proof["checked_sha"] != build["built_sha"]
                    or proof["checked_tree"] != build["build_tree_sha"]
                    or proof["check_context"] != "merge_result" or proof["result"] != "passed"
                    or proof["evaluator_bundle"] != scope["evaluator_bundle"]
                    or proof["candidate_validation"] != scope["validation_manifest"]
                    or inputs["criteria"] != scope["fix_criteria_digest"]):
                    return "unknown"
            versions = {entry["resolved_version"] for entry in manifest["artifacts"]
                        if entry["coordinate"] == "example:client" and entry["kind"] == "jar"
                        and entry["digest"] == files["app/client.jar"]}
            if versions == {version}:
                return outcome
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration, tarfile.TarError):
        pass
    return "unknown"


def assess_build(conn, root, repo, reference):
    build = execute(conn, """
        SELECT a.* FROM build_attestation a JOIN trusted_builder b USING (tenant_id,repo_id,builder_id)
        WHERE a.repo_id=:repo AND a.attestation_ref=:ref AND b.revoked_at IS NULL
    """, repo=repo, ref=reference).mappings().one_or_none()
    if build is None:
        return
    scopes = execute(conn, """
        SELECT DISTINCT c.campaign_id,c.library_coordinate,c.target_version,
            s.evaluator_bundle,s.fix_criteria_digest,p.merge_sha,proof.manifest AS merge_proof,
            p.input_manifest,p.validation_manifest
        FROM target_workload w
        JOIN campaign c USING (tenant_id,campaign_id)
        JOIN campaign_scope s USING (tenant_id,campaign_id)
        JOIN bundle_approval approval ON (approval.tenant_id,approval.purpose,approval.bundle_digest)
          =(s.tenant_id,'evaluator',s.evaluator_bundle) AND approval.withdrawn_at IS NULL
        LEFT JOIN LATERAL (
            SELECT p.pr_id,p.merge_sha,a.input_manifest,a.validation_manifest FROM pull_request p
            JOIN attempt a USING (tenant_id,campaign_id,repo_id,attempt_no)
            WHERE (p.tenant_id,p.campaign_id,p.repo_id)=(w.tenant_id,w.campaign_id,w.repo_id)
              AND p.state='merged' AND p.merge_sha=:sha
            ORDER BY p.created_at DESC,p.pr_id DESC LIMIT 1
        ) p ON true
        LEFT JOIN LATERAL (
            SELECT checks FROM fixture_pr_observation o
            WHERE o.tenant_id=w.tenant_id AND o.pr_id=p.pr_id
            ORDER BY provider_revision DESC LIMIT 1
        ) o ON true
        LEFT JOIN LATERAL (
            SELECT v.manifest FROM jsonb_to_recordset(o.checks)
                AS v(context text, checked_sha text, result text, manifest text)
            WHERE v.context='merge_result' AND v.checked_sha=p.merge_sha AND v.result='passed'
        ) proof ON true
        WHERE w.repo_id=:repo AND w.frozen_module=:module AND w.frozen_profile=:profile
    """, sha=build["built_sha"], repo=repo, module=build["module_name"], profile=build["build_profile"]).mappings()
    for scope in scopes:
        result = recorded_outcome(root, build, scope)
        manifest = {
            "version": 1, "campaign_id": str(scope["campaign_id"]), "repo_id": repo, "built_sha": build["built_sha"],
            "artifact_digest": build["artifact_digest"], "attestation_ref": reference, "build_profile": build["build_profile"],
            "module": build["module_name"], "evaluator_bundle": scope["evaluator_bundle"],
            "fix_criteria_digest": scope["fix_criteria_digest"], "result": result,
            "report_digest": store(root, {"environment": "synthetic-local", "result": result, "merge_proof": scope["merge_proof"]}),
            "packaged_output_digest": build["packaged_output_digest"], "dependency_manifest": build["dependency_manifest"],
        }
        evidence = store(root, manifest, "assessment-manifest")
        assessment = uuid5(NAMESPACE_URL, f"{build['tenant_id']}:{evidence}")
        execute(conn, """
            INSERT INTO artifact_assessment(tenant_id,campaign_id,repo_id,artifact_digest,build_profile,
                module_name,assessment_id,built_sha,evaluator_bundle,fix_criteria_digest,result,provenance_ref,
                packaged_output_digest,dependency_manifest,evidence_ref)
            VALUES (:tenant,:campaign_id,:repo_id,:artifact_digest,:build_profile,:module,:assessment,:built_sha,
                :evaluator_bundle,:fix_criteria_digest,:result,:attestation_ref,:packaged_output_digest,
                :dependency_manifest,:evidence)
            ON CONFLICT (tenant_id,assessment_id) DO NOTHING
        """, tenant=build["tenant_id"], assessment=assessment, evidence=evidence, **manifest)
