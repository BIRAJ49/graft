from copy import deepcopy

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ml.bundle import package
from ml.fixture import fixture
from ml.ranker import Candidate, infer
from ml.train import train, validate_splits
from services.worker.replay import read_object


def test_trained_shadow_bundle_is_reproducible_and_abstains_on_incomplete_types(tmp_path):
    cases = list(fixture())
    model, report = train(cases, "fixture")
    assert train(cases, "fixture") == (model, report)
    assert report["dataset_rights"] == ["synthetic"]
    held_out = report["families"]["replace_method"]
    assert held_out["decision"] == "shadow"
    assert held_out["ranker"]["accepted"] == 8
    assert held_out["ranker"]["incorrect"] == 0

    key = Ed25519PrivateKey.generate()
    bundle = package(tmp_path, model, report, key)
    assert read_object(tmp_path, bundle["manifest"]["weights_digest"]) == model
    case = deepcopy(cases[-1])
    for item in case["candidates"]:
        item["context_complete"] = False
    result = infer(model, case["operation_family"], [Candidate(**item) for item in case["candidates"]])
    assert result == {"candidate": None, "reason": "unresolved_typed_context"}


def test_dataset_rejects_cross_split_migration_leakage():
    cases = list(fixture())
    cases[-1]["migration_cluster"] = cases[0]["migration_cluster"]
    with pytest.raises(ValueError, match="crosses dataset splits"):
        validate_splits(cases)
