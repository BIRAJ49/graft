"""Validate Week 1 HTTP documents using the checked-in public contract."""

from functools import cache
import json

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
import yaml

from domain.commands import Problem
from services.api.config import ROOT

CONTRACTS = ROOT / "docs/contracts"
OPENAPI = CONTRACTS / "openapi.yaml"


@cache
def contract():
    return yaml.safe_load(OPENAPI.read_text())


@cache
def validator(schema_name):
    registry = Registry().with_resources(
        (path.as_uri(), Resource.from_contents(json.loads(path.read_text())))
        for path in (CONTRACTS / "manifests").glob("*.schema.json")
    )
    document = {
        "$id": OPENAPI.as_uri(),
        "components": contract()["components"],
        "$ref": f"#/components/schemas/{schema_name}",
    }
    return Draft202012Validator(document, registry=registry, format_checker=FormatChecker())


def validate_request(schema_name, value):
    error = next(validator(schema_name).iter_errors(value), None)
    if error is not None:
        field = ".".join(map(str, error.absolute_path)) or "body"
        raise Problem(422, "invalid_request", "The value does not match the API contract.", field[:512])
