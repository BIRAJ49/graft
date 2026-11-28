"""Train and evaluate Graft's typed binding ranker with independent split groups."""

import argparse
from datetime import date
import json
from math import sqrt
from pathlib import Path
from collections import defaultdict

import rfc8785

from domain.artifacts import sha
from ml.ranker import Candidate, FEATURES, MODEL_VERSION, SUPPORTED, fit, infer, pick, ranked, score

SPLITS = ("train", "calibration", "test")
MAX_DATASET_BYTES = 20 * 1024 * 1024


def load_cases(path):
    with path.open("rb") as source:
        contents = source.read(MAX_DATASET_BYTES + 1)
    if not contents or len(contents) > MAX_DATASET_BYTES:
        raise ValueError("Expected a bounded nonempty dataset")
    rows = [json.loads(line) for line in contents.splitlines() if line.strip()]
    return rows, sha(contents)


def validate_splits(cases):
    owners = {}
    ids = set()
    dates = defaultdict(list)
    for case in cases:
        split = case["split"]
        family = case["operation_family"]
        scope = ("project_family", "migration_cluster", "content_fingerprint")
        if split not in SPLITS or family not in SUPPORTED or not case["review_ref"] or not case["rights_ref"]:
            raise ValueError("Each case needs a supported family, rights, review and split")
        if case["rights"] not in ("synthetic", "licensed", "consented"):
            raise ValueError("Unsupported data rights")
        if not case["id"] or case["id"] in ids:
            raise ValueError("Duplicate case identity")
        ids.add(case["id"])
        for grouping in scope:
            identity = (grouping, case[grouping])
            if not identity[1] or owners.setdefault(identity, split) != split:
                raise ValueError("Project family, migration cluster or fingerprint crosses dataset splits")
        dates[split].append(date.fromisoformat(case["reviewed_at"]))
        candidates = [Candidate(**item) for item in case["candidates"]]
        candidate_ids = {item.id for item in candidates}
        if not 1 <= len(candidates) <= 100 or len(candidate_ids) != len(candidates):
            raise ValueError("Examples require 1 through 100 distinct candidates")
        if case["expected"] is not None and case["expected"] not in candidate_ids:
            raise ValueError("Reviewed answer is outside the enumerated catalog")
    if set(dates) != set(SPLITS) or any(max(dates[a]) >= min(dates[b]) for a, b in zip(SPLITS, SPLITS[1:])):
        raise ValueError("Train, calibration and test sets must be time-ordered")


def grouped(cases, split, family):
    return [(case["expected"], [Candidate(**value) for value in case["candidates"]])
            for case in cases if case["split"] == split and case["operation_family"] == family]


def calibrate(weights, cases):
    scored = [(expected, ranked(candidates, lambda candidate: score(weights, candidate))) for expected, candidates in cases]
    thresholds = sorted({0.5, 1.0, *(rows[0][0] for _, rows in scored if rows and rows[0][0] >= 0.5)})
    for threshold in thresholds:
        selections = [(expected, pick(rows, threshold)) for expected, rows in scored]
        if any(picked is not None for _, picked in selections) and all(picked is None or picked == expected for expected, picked in selections):
            return threshold
    return 1.0


def measure(cases, choose):
    predictions = [(expected, choose(candidates)) for expected, candidates in cases]
    proposed = sum(picked is not None for _, picked in predictions)
    correct = sum(picked is not None and picked == expected for expected, picked in predictions)
    ratio = correct / proposed if proposed else 0.0
    z = 1.96
    if proposed:
        span = z * sqrt(ratio * (1 - ratio) / proposed + z * z / (4 * proposed * proposed))
        top = ratio + z * z / (2 * proposed)
        precision_95 = [max(0, (top - span) / (1 + z * z / proposed)), min(1, (top + span) / (1 + z * z / proposed))]
    else:
        precision_95 = None
    return {
        "cases": len(cases), "eligible_repairs": sum(expected is not None for expected, _ in predictions),
        "proposals": proposed, "accepted": correct, "incorrect": proposed - correct,
        "abstained": len(cases) - proposed, "precision": ratio, "precision_95": precision_95,
    }


def train(cases, dataset_digest):
    validate_splits(cases)
    model = {"version": MODEL_VERSION, "features": list(FEATURES), "families": {}}
    reports = {}
    for family in sorted({item["operation_family"] for item in cases}):
        train_rows = grouped(cases, "train", family)
        calibration = grouped(cases, "calibration", family)
        test = grouped(cases, "test", family)
        examples = [(item, int(item.id == expected)) for expected, candidates in train_rows for item in candidates if item.eligible]
        if {label for _, label in examples} != {0, 1} or not calibration or not test:
            reports[family] = {"decision": "shadow", "reason": "insufficient_independent_cases"}
            continue
        weights = fit(examples)
        threshold = calibrate(weights, calibration)
        model["families"][family] = {"weights": weights, "threshold": threshold}
        reports[family] = {
            "decision": "shadow",
            "train_cases": len(train_rows), "calibration_cases": len(calibration),
            "ranker": measure(test, lambda values: infer(model, family, values)["candidate"]),
            "typed_rule": measure(test, lambda values: pick(ranked(values, lambda item: item.features[1] * 0.6 + item.features[3] * 0.4), 0.7)),
            "same_type_identifier": measure(test, lambda values: pick(ranked(values, lambda item: item.features[0]), 0.5)),
            "version_only": measure(test, lambda values: pick(ranked(values, lambda item: item.features[0]), 0.5)
                                    if family == "update_maven_property" else None),
        }
    scorecard = {
        "version": 1, "dataset_digest": dataset_digest, "review_budget_per_case": 1,
        "dataset_rights": sorted({case["rights"] for case in cases}), "families": reports,
        "gate": "independent_verification_and_staging_pending",
    }
    return model, scorecard


def write_tracking(rows, output, artifacts):
    import mlflow
    import pyarrow as pa
    import pyarrow.parquet as pq

    parquet = output / "lineage.parquet"
    lineage = [{key: case[key] for key in ("id", "split", "operation_family", "project_family", "rights", "reviewed_at")}
               for case in rows]
    pq.write_table(pa.Table.from_pylist(lineage), parquet)
    tracking = output / "mlflow.db"
    mlflow.set_tracking_uri("sqlite:///" + str(tracking.absolute()))
    experiment = mlflow.get_experiment_by_name("graft-shadow")
    experiment_id = experiment.experiment_id if experiment is not None else mlflow.create_experiment(
        "graft-shadow", artifact_location=(output / "tracking-artifacts").absolute().as_uri()
    )
    with mlflow.start_run(run_name="typed-binding-ranker", experiment_id=experiment_id):
        for artifact in [*artifacts, parquet]:
            mlflow.log_artifact(str(artifact))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--track", action="store_true", help="Write Parquet lineage and local MLflow artifacts")
    args = parser.parse_args()
    cases, dataset_digest = load_cases(args.dataset)
    model, scorecard = train(cases, dataset_digest)
    args.output.mkdir(parents=True, exist_ok=True)
    artifacts = []
    for name, value in (("weights", model), ("scorecard", scorecard)):
        artifact = args.output / (name + ".json")
        artifact.write_bytes(rfc8785.dumps(value))
        artifacts.append(artifact)
    if args.track:
        write_tracking(cases, args.output, artifacts)
    print(json.dumps({"dataset": dataset_digest, "families": scorecard["families"]}, indent=2))


if __name__ == "__main__":
    main()
