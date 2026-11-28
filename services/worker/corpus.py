"""Fixture-only Week 8 inventory; independent examples require explicit review and rights."""

import argparse
import json
from pathlib import Path

from services.worker.replay import read_object, store


def inventory(output, result):
    seed = read_object(output, result["seed"])
    orders = next(t for t in result["targets"] if t["repo_id"] == 102)
    search = next(t for t in result["targets"] if t["repo_id"] == 103)
    reporting = next(t for t in result["targets"] if t["repo_id"] == 104)
    value = dict(
        version=1,
        environment="synthetic-local",
        independent_reviewed_examples=[],
        fixture_only_examples=[
            dict(
                id="billing-reviewed-fixture",
                library_family="example:client",
                before_sha=seed["before"],
                after_sha=seed["after"],
                rights="Graft-generated fictional fixture; not independent training data",
                independent=False,
                index_before=seed["before_index"],
                index_after=seed["after_index"],
            ),
            dict(
                id="orders-transferred-fixture",
                library_family="example:client",
                before_sha=orders["base_sha"],
                after_sha=read_object(output, orders["fixed_index"])["source_sha"],
                rights="Graft-generated fictional fixture; not independent training data",
                independent=False,
                edit_plan=orders["edit_plan"],
                index_before=orders["index"],
                index_after=orders["fixed_index"],
            ),
            dict(
                id="reporting-already-fixed-fixture",
                library_family="example:client",
                before_sha=reporting["base_sha"],
                rights="Graft-generated fictional fixture; not independent training data",
                independent=False,
                index=reporting["index"],
            ),
        ],
        known_lookalikes=[
            dict(
                id="unrelated-receiver",
                path="ledger/src/main/java/example/ledger/Unrelated.java",
                expected="unchanged",
                receiver="example.ledger.Unrelated.Formatter",
            ),
            dict(
                id="ambiguous-argument",
                repo_id=103,
                source_sha=search["base_sha"],
                index=search["index"],
                expected="needs_review",
            ),
        ],
        training_eligible=False,
        independent_gate="open",
        independent_required_fields=[
            "source_repository",
            "license_or_consent_reference",
            "library_family",
            "seed_before_sha",
            "seed_after_sha",
            "target_before_sha",
            "target_reviewed_after_sha",
            "review_evidence",
            "known_lookalikes",
            "split_group",
        ],
    )
    key = store(output, value)
    return {**value, "inventory_digest": key}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--result", type=Path, required=True)
    args = p.parse_args()
    result = inventory(args.output.resolve(), json.loads(args.result.read_text()))
    (args.output / "corpus-inventory.json").write_text(json.dumps(result, indent=2))
    print(result["inventory_digest"])


if __name__ == "__main__":
    main()
