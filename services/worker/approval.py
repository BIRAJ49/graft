"""Explicit local fixture evaluator approval, never a staging trust receipt."""

import argparse
import json
import os
from pathlib import Path

import rfc8785
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import create_engine

from domain.artifacts import sha
from services.api.config import ROOT, postgres_url
from services.api.database import execute
from services.api.fixtures import PRIMARY_TENANT
from services.worker.replay import baseline, read_object, store


def bundle(result, output):
    tool = result["tool"]
    score = store(
        output,
        {
            "environment": "synthetic-local",
            "targets": [
                {
                    "repo_id": t["repo_id"],
                    "decision": t["decision"],
                    "checks": {k: v["status"] for k, v in t["builds"].items()},
                }
                for t in result["targets"]
            ],
        },
    )
    manifest = dict(
        version=1,
        purpose="evaluator",
        engine_artifact_digest=tool,
        feature_schema_digest=sha(
            (ROOT / "docs/contracts/manifests/index-manifest.schema.json").read_bytes()
        ),
        tool_digest=tool,
        evaluation_scorecard_digest=score,
        operation_families=["replace_method", "update_maven_property"],
    )
    return manifest, store(output, manifest, "model-bundle")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get("GRAFT_ENVIRONMENT") != "development":
        parser.error("Development-only approval")
    result = json.loads(args.result.read_text())
    if result["environment"] != "synthetic-local" or [
        t["decision"] for t in result["targets"]
    ] != ["applicable", "needs_review", "already_fixed", "needs_review"]:
        parser.error("Synthetic acceptance required")
    output = args.output.resolve()
    approve(result, output, os.environ["GRAFT_APPROVER_DATABASE_URL"])


def approve(result, output, url):
    if os.environ.get("GRAFT_ENVIRONMENT") != "development":
        raise RuntimeError("Development only")
    if result["environment"] != "synthetic-local" or [
        t["decision"] for t in result["targets"]
    ] != ["applicable", "needs_review", "already_fixed", "needs_review"]:
        raise RuntimeError("Synthetic acceptance required")
    for t in result["targets"]:
        evidence = read_object(output, t["evidence_digest"])
        if evidence != {k: v for k, v in t.items() if k != "evidence_digest"}:
            raise RuntimeError("Evidence mismatch")
        read_object(output, t["index"])
        for b in t["builds"].values():
            read_object(output, b["verification"])
    engine = create_engine(postgres_url(url))
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL ROLE graft_approver")
            conn.exec_driver_sql("SET LOCAL search_path TO graft, pg_catalog, pg_temp")
            execute(
                conn,
                "SELECT set_config('graft.tenant_id',:tenant,true)",
                tenant=str(PRIMARY_TENANT),
            )
            for manifest, key in (
                baseline(output, result["tool"]),
                bundle(result, output),
            ):
                signer = Ed25519PrivateKey.generate()
                signature = store(
                    output,
                    {
                        "environment": "synthetic-local",
                        "public_key": signer.public_key().public_bytes_raw().hex(),
                        "signature": signer.sign(rfc8785.dumps(manifest)).hex(),
                        "manifest": key,
                    },
                )
                execute(
                    conn,
                    """INSERT INTO bundle_approval (tenant_id,purpose,bundle_digest,signature_ref,evaluation_ref,manifest_ref,operation_families)
                    VALUES (:tenant,:purpose,:key,:signature,:score,:ref,:families) ON CONFLICT DO NOTHING""",
                    tenant=PRIMARY_TENANT,
                    purpose=manifest["purpose"],
                    key=key,
                    signature=signature,
                    score=manifest["evaluation_scorecard_digest"],
                    ref=key,
                    families=manifest["operation_families"],
                )
        return bundle(result, output)[1]
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
