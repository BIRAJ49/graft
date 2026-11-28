"""Shared HTTP command invariants and canonical request identities."""

from dataclasses import dataclass
from hashlib import sha256

import rfc8785


@dataclass
class Problem(Exception):
    status: int
    code: str
    message: str
    field: str | None = None


def digest(value):
    try:
        return "sha256:" + sha256(rfc8785.dumps(value)).hexdigest()
    except (rfc8785.CanonicalizationError, UnicodeError) as error:
        raise Problem(422, "invalid_json_value", "A JSON value cannot be canonicalized.") from error


def not_found():
    return Problem(404, "not_found", "The resource is unavailable.")


def forbidden():
    return Problem(403, "forbidden", "This action requires additional permission.")


def require_revision(persisted, expected):
    if persisted != expected:
        raise Problem(409, "stale_revision", "Refresh the current revision before retrying.", "expected_revision")
