"""Generate fictional binding labels for a repeatable smoke run."""

import argparse
import json
from pathlib import Path

from ml.train import SPLITS


def fixture():
    for i, split in enumerate(SPLITS, 1):
        for j in range(12):
            positive = [0.3 + (j % 4) / 10, 1, 0.9, 0.9, 0.9]
            decoy = [0.9, 0.2 + (j % 4) / 10, 0.6, 0.2, 0.4]
            candidates = [
                {"id": "typed", "features": positive},
                {"id": "lookalike", "features": decoy},
            ]
            expected = "typed" if j % 3 else None
            if expected is None:
                candidates[0]["features"] = [0.9, 0.2, 0.6, 0.1, 0.3]
            flags = {"type_resolved": True, "role_verified": True, "context_complete": True, "guards_preserved": True}
            yield {
                "id": f"synthetic-{i}-{j}", "split": split,
                "project_family": f"fictional-group-{i}", "migration_cluster": f"generated-{i}-{j}",
                "content_fingerprint": f"synthetic-fingerprint-{i}-{j}", "reviewed_at": f"2025-0{i}-{j+1:02d}",
                "operation_family": "replace_method", "rights": "synthetic", "rights_ref": "graft-generated",
                "review_ref": f"fixture-label-{i}-{j}", "candidates": [{**item, **flags} for item in candidates],
                "expected": expected,
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.output.open("x") as destination:
        for row in fixture():
            destination.write(json.dumps(row, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
