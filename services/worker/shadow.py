"""Observe signed ranker decisions without changing the deterministic attempt."""

from pathlib import Path

from domain.artifacts import sha
from ml import ranker
from services.api.database import execute
from services.worker.replay import read_object, store, validate_manifest


def candidates_for(site):
    if len(site["arguments"]) != 1:
        return
    old = site["arguments"][0]
    expected_roles = set(old["role_tags"])
    for binding in site["in_scope_symbols"]:
        role_match = bool(expected_roles and expected_roles <= set(binding["role_tags"]))
        provenance = old.get("provenance_digest")
        matches_provenance = bool(provenance and provenance == binding.get("provenance_digest"))
        yield ranker.Candidate(
            id=binding["symbol"], type_resolved=old["resolved_type"] == binding["resolved_type"],
            role_verified=role_match, context_complete=site["context_complete"],
            guards_preserved=matches_provenance or not site["control_flow_guards"],
            features=(0.0, float(role_match), float(binding["origin"] in ("parameter", "local")),
                      float(matches_provenance), float(not site["control_flow_guards"])),
        )


def evaluate(root, bundle, target_key, seed_key):
    manifest = read_object(root, bundle)
    validate_manifest(manifest, "model-bundle")
    if manifest["purpose"] != "ranker" or manifest["engine_artifact_digest"] != sha(Path(ranker.__file__).read_bytes()):
        raise ValueError("Unsupported ranker implementation")
    model = read_object(root, manifest["weights_digest"])
    schema = read_object(root, manifest["feature_schema_digest"])
    if schema != {"version": 1, "features": list(ranker.FEATURES)}:
        raise ValueError("Unsupported shadow feature schema")
    target, seed = read_object(root, target_key), read_object(root, seed_key)
    changes = {change["before_signature"] for change in seed.get("reviewed_changes", [])}
    decisions = []
    sites = (site for module in target["modules"] for site in module["sites"] if site["signature"] in changes)
    for site in sites:
        if len(decisions) >= 100:
            raise ValueError("Shadow site limit exceeded")
        candidates = list(candidates_for(site))
        if len(candidates) > 100:
            decision = {"candidate": None, "reason": "candidate_limit"}
        else:
            decision = ranker.infer(model, "replace_method", candidates)
        decisions.append({"site": site["symbol"], **decision})
    return decisions


def record(conn, root, inputs, out):
    bundle = inputs.get("shadow_ranker_bundle")
    if not bundle:
        return None
    artifacts = out["artifacts"]
    trusted = execute(conn, "SELECT lock_preview_approval('ranker',:bundle)", bundle=bundle).scalar_one()
    if not trusted:
        result = {"status": "withdrawn"}
    else:
        try:
            decisions = evaluate(root, bundle, artifacts["target_index"], artifacts["seed_index"])
            result = {"status": "observed", "decisions": decisions}
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            result = {"status": "unavailable"}
    return store(root, {
        "environment": "synthetic-local", "bundle": bundle, "tenant_id": inputs["tenant_id"],
        "campaign_id": inputs["campaign_id"], "attempt": inputs["attempt"], "repo_id": inputs["repo_id"],
        "target_index": artifacts["target_index"], "seed_index": artifacts["seed_index"], **result,
    })
