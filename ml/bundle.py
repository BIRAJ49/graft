"""Package a trained ranker for signed shadow-only enrollment."""

import argparse
import json
from pathlib import Path

import rfc8785

from domain.artifacts import store_blob
from services.worker.replay import store
from services.worker.sign_exports import load_key
from ml import ranker


def package(directory, model, scorecard, key):
    families = sorted(model["families"])
    if not families or any(scorecard["families"].get(family, {}).get("decision") != "shadow" for family in families):
        raise ValueError("Each packaged operation needs a shadow scorecard")
    stored_scorecard = {**scorecard, "families": {family: scorecard["families"][family] for family in families}}
    engine = Path(ranker.__file__).read_bytes()
    engine_digest = store_blob(directory, engine)
    manifest = {
        "version": 1,
        "purpose": "ranker",
        "engine_artifact_digest": engine_digest,
        "feature_schema_digest": store(directory, {"version": 1, "features": list(ranker.FEATURES)}),
        "tool_digest": engine_digest,
        "evaluation_scorecard_digest": store(directory, stored_scorecard),
        "operation_families": families,
        "weights_digest": store(directory, model),
        "calibration": [
            {"operation_family": family, "minimum_confidence": model["families"][family]["threshold"]}
            for family in families
        ],
    }
    bundle = store(directory, manifest, "model-bundle")
    signature = store(directory, {
        "key_id": key.public_key().public_bytes_raw().hex(),
        "manifest": bundle,
        "signature": key.sign(rfc8785.dumps(manifest)).hex(),
    })
    return {"bundle_digest": bundle, "signature_ref": signature, "manifest": manifest, "reason": "Enroll shadow ranker"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-directory", type=Path, required=True)
    parser.add_argument("--evidence-directory", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    args = parser.parse_args()
    run = args.run_directory
    result = package(args.evidence_directory, json.loads((run / "weights.json").read_text()),
                     json.loads((run / "scorecard.json").read_text()), load_key(args.key_file))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
