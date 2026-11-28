"""Portable, abstention-first ranking of pre-enumerated typed edit bindings."""

from dataclasses import dataclass
from math import exp, isfinite

FEATURES = ("identifier_match", "role_overlap", "nearby_scope", "provenance_match", "guard_similarity")
MIN_MARGIN = 0.08
MODEL_VERSION = 1
SUPPORTED = {"replace_method", "map_argument", "update_maven_property", "replace_import"}


@dataclass(frozen=True)
class Candidate:
    id: str
    type_resolved: bool
    role_verified: bool
    context_complete: bool
    guards_preserved: bool
    features: tuple[float, ...]

    def __post_init__(self):
        if not self.id or len(self.id) > 512 or len(self.features) != len(FEATURES):
            raise ValueError("Invalid candidate identity or feature count")
        if any(type(value) not in (int, float) or not 0 <= value <= 1 for value in self.features):
            raise ValueError("Features must be finite values within the versioned range")
        if any(type(flag) is not bool for flag in (self.type_resolved, self.role_verified, self.context_complete, self.guards_preserved)):
            raise ValueError("Typed eligibility fields must be explicit booleans")

    @property
    def eligible(self):
        return self.type_resolved and self.role_verified and self.context_complete and self.guards_preserved


def score(weights, candidate):
    z = weights[0] + sum(value * weight for value, weight in zip(candidate.features, weights[1:], strict=True))
    return 1 / (1 + exp(-max(-60, min(60, z))))


def ranked(candidates, scorer):
    return sorted(((scorer(item), item.id) for item in candidates if item.eligible), key=lambda item: (-item[0], item[1]))


def pick(rows, threshold, margin=MIN_MARGIN):
    if not rows or rows[0][0] < threshold:
        return None
    if len(rows) > 1 and rows[0][0] - rows[1][0] < margin:
        return None
    return rows[0][1]


def infer(model, family, candidates):
    if model.get("version") != MODEL_VERSION or model.get("features") != list(FEATURES):
        raise ValueError("Unsupported ranker format")
    if len(candidates) > 100 or len({candidate.id for candidate in candidates}) != len(candidates):
        raise ValueError("Expected at most 100 distinct candidate bindings")
    spec = model["families"].get(family) if family in SUPPORTED else None
    if spec is None:
        return {"candidate": None, "reason": "unsupported_operation"}
    if not any(candidate.eligible for candidate in candidates):
        return {"candidate": None, "reason": "unresolved_typed_context"}
    weights, threshold = spec["weights"], spec["threshold"]
    if (len(weights) != len(FEATURES) + 1
        or any(type(w) not in (float, int) or not isfinite(w) or abs(w) > 64 for w in weights)
        or type(threshold) not in (float, int) or not 0 <= threshold <= 1):
        raise ValueError("Invalid calibrated weights")
    values = ranked(candidates, lambda item: score(weights, item))
    selected = pick(values, threshold)
    return {"candidate": selected, "reason": "matched" if selected else "low_confidence_or_ambiguous"}


def fit(samples, iterations=400, rate=0.15, regularization=0.01):
    weights = [0.0] * (len(FEATURES) + 1)
    if {label for _, label in samples} != {0, 1}:
        raise ValueError("Training requires both reviewed positives and negatives")
    for _ in range(iterations):
        gradient = [0.0] * len(weights)
        for candidate, label in samples:
            error = score(weights, candidate) - label
            for i, value in enumerate((1.0, *candidate.features)):
                gradient[i] += error * value
        for i, difference in enumerate(gradient):
            l2 = regularization * weights[i] if i else 0.0
            weights[i] -= rate * (difference / len(samples) + l2)
    return [round(weight, 12) for weight in weights]
