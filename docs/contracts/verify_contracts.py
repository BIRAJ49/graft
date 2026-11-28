"""Validate Graft's local design contracts and roadmap."""

import json
import re
from datetime import datetime
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker
from openapi_pydantic.v3.v3_1 import OpenAPI
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
CONTRACTS = DOCS / "contracts"
FORMAT_CHECKER = FormatChecker()
DIGEST = "sha256:" + "a" * 64
GIT_SHA = "b" * 40
IDENTITY = "75f9de6b-7b89-483e-9ec1-338614cba95b"
MAX_SAFE_INTEGER = 9007199254740991


@FORMAT_CHECKER.checks("date-time", raises=ValueError)
def check_date_time(value):
    if not isinstance(value, str):
        return True
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:[Zz]|[+-][0-9]{2}:[0-9]{2})", value):
        return False
    return datetime.fromisoformat(value.upper()).utcoffset() is not None


def json_file(path):
    with path.open() as handle:
        return json.load(handle)


def resolve_ref(document, source, reference):
    filename, _, pointer = reference.partition("#")
    if filename:
        path = (source.parent / filename).resolve()
        if not path.is_relative_to(CONTRACTS):
            raise ValueError(f"Reference outside contract directory: {reference}")
        document = json_file(path)
    for token in pointer.split("/")[1:]:
        document = document[token.replace("~1", "/").replace("~0", "~")]
    return document


def validate_refs(document, source, value):
    if isinstance(value, dict):
        if "$ref" in value:
            resolve_ref(document, source, value["$ref"])
        for child in value.values():
            validate_refs(document, source, child)
    elif isinstance(value, list):
        for child in value:
            validate_refs(document, source, child)


def validate_wire_integer_limits(value):
    if isinstance(value, dict):
        if value.get("type") == "integer" and value.get("maximum", MAX_SAFE_INTEGER + 1) > MAX_SAFE_INTEGER:
            raise ValueError(f"Wire integer requires a safe-integer ceiling: {value}")
        for child in value.values():
            validate_wire_integer_limits(child)
    elif isinstance(value, list):
        for child in value:
            validate_wire_integer_limits(child)


def validate_api():
    path = CONTRACTS / "openapi.yaml"
    api = yaml.safe_load(path.read_text())
    OpenAPI.model_validate(api)
    validate_refs(api, path, api)
    validate_wire_integer_limits(api)
    operation_ids = set()
    for route, methods in api["paths"].items():
        for method, operation in methods.items():
            op_id = operation["operationId"]
            if op_id in operation_ids:
                raise ValueError(f"Duplicate operationId: {op_id}")
            operation_ids.add(op_id)
            parameters = [
                resolve_ref(api, path, p["$ref"]) if "$ref" in p else p
                for p in operation.get("parameters", [])
            ]
            required_path = {p["name"] for p in parameters if p["in"] == "path" and p["required"]}
            if required_path != set(re.findall(r"\{([^}]+)\}", route)):
                raise ValueError(f"Path parameters do not match {route}")
            if method != "get" and operation.get("security") == [{"Session": []}]:
                headers = {p["name"] for p in parameters if p["in"] == "header" and p["required"]}
                session_mutation = op_id in {"selectTenant", "logout"}
                needed = {"X-CSRF-Token"} if session_mutation else {"Idempotency-Key", "X-CSRF-Token"}
                if not needed <= headers or (session_mutation and "Idempotency-Key" in headers):
                    raise ValueError(f"Missing mutation headers: {op_id}")
    for schema in api["components"]["schemas"].values():
        Draft202012Validator.check_schema(schema)
    return api, operation_ids


def validate_worker():
    path = CONTRACTS / "work-message.schema.json"
    schema = json_file(path)
    Draft202012Validator.check_schema(schema)
    validate_refs(schema, path, schema)
    validate_wire_integer_limits(schema)
    validator = Draft202012Validator(schema, format_checker=FORMAT_CHECKER)
    payloads = {
        "index": {"source_archive": DIGEST, "resolver_profile": DIGEST, "dependency_manifest": DIGEST},
        "rank": {"seed_index": DIGEST, "target_index": DIGEST, "engine_kind": "rule_baseline", "engine_bundle": DIGEST},
        "verify": {"source_archive": DIGEST, "build_profile": DIGEST, "mode": "candidate",
                   "edit_plan": DIGEST, "dependency_manifest": DIGEST, "build_tree_sha": "c" * 40},
        "assess": {
            "source_archive": DIGEST, "built_sha": GIT_SHA, "artifact_digest": DIGEST,
            "attestation_ref": "fixture", "build_profile": DIGEST, "module": "billing",
            "evaluator_bundle": DIGEST, "fix_criteria_digest": DIGEST, "dependency_manifest": DIGEST,
            "packaged_output_digest": DIGEST,
        },
    }
    for stage, stage_input in payloads.items():
        envelope = {
            "schema_version": 1, "stage": stage, "tenant_id": IDENTITY, "campaign_id": IDENTITY, "repo_id": 1,
            "attempt": 0 if stage in {"index", "assess"} else 1, "job_id": IDENTITY, "lease_token": IDENTITY,
            "base_sha": GIT_SHA, "input_digest": DIGEST,
        }
        payload = {
            "deadline": "2026-11-27T12:00:00Z", "policy_digest": DIGEST, "scope_digest": DIGEST,
            "tool_digest": DIGEST, "stage_input": stage_input,
        }
        request = {**envelope, "message_type": "request", "payload": payload}
        validator.validate(request)
        validator.validate({
            **envelope, "message_type": "result",
            "payload": {"output_manifest": DIGEST, "completed_at": "2026-11-27T11:59:00Z"},
        })
        validator.validate({
            **envelope, "message_type": "failure",
            "payload": {"reason": "unresolved_type_attribution", "report_digest": DIGEST},
        })
        if validator.is_valid({**request, "payload": {**payload, "stage_input": {}}}):
            raise ValueError(f"Worker accepted an empty {stage} input")
        required_proof = {
            "verify": ("build_tree_sha", "edit_plan", "dependency_manifest"),
            "assess": ("fix_criteria_digest", "packaged_output_digest", "dependency_manifest"),
        }
        for key in required_proof.get(stage, ()):
            incomplete = {name: value for name, value in stage_input.items() if name != key}
            if validator.is_valid({**request, "payload": {**payload, "stage_input": incomplete}}):
                raise ValueError(f"Worker accepted {stage} without {key}")


def first_json_example(path):
    match = re.search(r"```json\n(.*?)\n```", path.read_text(), re.DOTALL)
    return json.loads(match[1])


def sql_check_values(sql_file, table, field):
    sql = (DOCS / sql_file).read_text()
    body = re.search(rf"CREATE TABLE {table} \(\n(.*?)\n\)", sql, re.DOTALL)[1]
    allowed = re.search(rf"CHECK \({field}\s+IN\s*\(([^)]+)\)", body)[1]
    return set(re.findall(r"'([^']+)'", allowed))


def validate_shared_enums(api):
    schemas = api["components"]["schemas"]
    checks = [
        ("campaign", "state", schemas["CampaignState"]["enum"]),
        ("attempt", "state", schemas["Attempt"]["properties"]["state"]["enum"]),
        ("pull_request", "state", schemas["PullRequest"]["properties"]["state"]["enum"]),
        ("target", "decision", schemas["Target"]["properties"]["decision"]["enum"]),
        ("membership", "role", schemas["Member"]["properties"]["role"]["enum"]),
        ("review_decision", "outcome", schemas["Decision"]["properties"]["outcome"]["enum"]),
    ]
    for table, field, values in checks:
        if sql_check_values("schema.sql", table, field) != set(values):
            raise ValueError(f"SQL and API enum mismatch for {table}.{field}")
    manifests = CONTRACTS / "manifests"
    for methods in api["paths"].values():
        read = methods.get("get", {})
        if read.get("operationId") == "getAttemptArtifact":
            kinds = next(p["schema"]["enum"] for p in read["parameters"] if p.get("name") == "kind")
            if sql_check_values("schema.sql", "attempt_artifact", "kind") != set(kinds):
                raise ValueError("Attempt artifact kinds differ between SQL and the API")
            break
    if sql_check_values("production.sql", "repo_grant", "level") != set(
        schemas["RepoGrant"]["properties"]["level"]["enum"]
    ):
        raise ValueError("Repository grant levels differ between SQL and the API")
    assessments = json_file(manifests / "assessment-manifest.schema.json")
    outcomes = sql_check_values("schema.sql", "artifact_assessment", "result")
    if outcomes != set(assessments["properties"]["result"]["enum"]) or outcomes != set(
        schemas["WorkloadAssessment"]["properties"]["result"]["enum"]
    ):
        raise ValueError("Assessment outcomes differ between SQL and the worker manifest")
    for field in ("check_context", "result"):
        if sql_check_values("schema.sql", "pr_head_verification", field) != set(
            schemas["HeadVerification"]["properties"][field]["enum"]
        ):
            raise ValueError(f"Verification enum mismatch for {field}")
    snapshot = json_file(manifests / "evidence-snapshot.schema.json")
    status = snapshot["properties"]["workloads"]["items"]["properties"]["status"]["enum"]
    if set(status) != set(schemas["EvidenceStatus"]["enum"]):
        raise ValueError("Evidence statuses differ between the snapshot and the API")
    profile = json_file(manifests / "build-profile.schema.json")
    plan = json_file(manifests / "edit-plan.schema.json")
    if set(profile["properties"]["checks"]["items"]["enum"]) != set(plan["properties"]["validation"]["items"]["enum"]):
        raise ValueError("Build profile and edit plan verification classes differ")
    worker = json_file(CONTRACTS / "work-message.schema.json")["$defs"]
    validation = json_file(manifests / "validation-manifest.schema.json")
    if set(validation["properties"]["build_mode"]["enum"]) != set(worker["verifyInput"]["properties"]["mode"]["enum"]):
        raise ValueError("Worker and stored verification modes differ")
    abstentions = plan["properties"]["abstentions"]["items"]["properties"]["reason"]["enum"]
    if not set(abstentions) <= set(worker["failure"]["properties"]["reason"]["enum"]):
        raise ValueError("Edit-plan abstentions include an unrecognized worker outcome")


def validate_endpoint_fixtures(api, registry):
    operations = {
        operation["operationId"]: operation
        for methods in api["paths"].values() for operation in methods.values()
    }
    cases = json_file(CONTRACTS / "fixtures/api.json")
    for case in cases:
        op_id = case["operation"]
        operation = operations[op_id]
        sections = {
            "request": operation.get("requestBody"),
            "response": operation["responses"].get(str(case.get("status"))),
        }
        for kind, section in sections.items():
            if kind not in case:
                continue
            schema = section["content"]["application/json"]["schema"]
            contract = {"$id": (CONTRACTS / "openapi.yaml").as_uri(),
                        "components": api["components"], "allOf": [schema]}
            validator = Draft202012Validator(contract, registry=registry, format_checker=FORMAT_CHECKER)
            validator.validate(case[kind])
            for overrides in case.get(f"invalid_{kind}_overrides", []):
                if validator.is_valid({**case[kind], **overrides}):
                    raise ValueError(f"{op_id} accepted invalid {kind}: {sorted(overrides)}")
    return len(cases)


def validate_docs(api, operations):
    manifests = sorted((CONTRACTS / "manifests").glob("*.schema.json"))
    fixtures = json_file(CONTRACTS / "fixtures/manifests.json")
    names = {path.name.removesuffix(".schema.json") for path in manifests}
    if names != set(fixtures):
        raise ValueError(f"Manifest fixture coverage differs from the schema set: {names ^ set(fixtures)}")
    for path in manifests:
        schema = json_file(path)
        Draft202012Validator.check_schema(schema)
        validate_refs(schema, path, schema)
        validate_wire_integer_limits(schema)
        name = path.name.removesuffix(".schema.json")
        fixture = fixtures[name]
        validator = Draft202012Validator(schema, format_checker=FORMAT_CHECKER)
        validator.validate(fixture["valid"])
        if validator.is_valid({**fixture["valid"], **fixture["invalid_overrides"]}):
            raise ValueError(f"Invalid golden payload accepted for {name}")
        if name == "edit-plan":
            validator.validate({**fixture["valid"], "operations": []})
        if name == "resolved-dependencies":
            candidate = {**fixture["valid"], "input_kind": "candidate", "edit_plan": DIGEST}
            validator.validate(candidate)
            if validator.is_valid({**fixture["valid"], "input_kind": "candidate"}):
                raise ValueError("Candidate cache accepted without edit-plan identity")
            identities = {
                (item["coordinate"], item["resolved_version"], item["packaging"], item.get("classifier", ""))
                for item in candidate["artifacts"]
            }
            if len(identities) != len(candidate["artifacts"]):
                raise ValueError("Resolved artifact fixture has duplicate Maven identities")
    Draft202012Validator(
        json_file(CONTRACTS / "manifests/edit-plan.schema.json"), format_checker=FORMAT_CHECKER,
    ).validate(first_json_example(DOCS / "model.md"))
    Draft202012Validator(
        api["components"]["schemas"]["Observation"], format_checker=FORMAT_CHECKER,
    ).validate(first_json_example(DOCS / "workflow.md"))
    registry = Registry().with_resources((path.as_uri(), Resource.from_contents(json_file(path))) for path in manifests)
    endpoint_case_count = validate_endpoint_fixtures(api, registry)
    api_base = (CONTRACTS / "openapi.yaml").as_uri()
    target_contract = {"$id": api_base, "components": api["components"], "$ref": "#/components/schemas/Target"}
    target_validator = Draft202012Validator(target_contract, registry=registry, format_checker=FORMAT_CHECKER)
    target = {
        "repo_id": 1, "branch": "main", "owner_team": "fixture", "decision": "needs_review",
        "mapping_gap": False, "workloads": [], "full_name": "example/billing", "build_profile": DIGEST,
        "decision_evidence": fixtures["target-decision-evidence"]["valid"], "required_checks": [],
        "workload_ids": [], "unmapped_workloads": [],
    }
    target_validator.validate(target)
    if target_validator.is_valid({**target, "decision_evidence": {}}):
        raise ValueError("The OpenAPI Target accepted untyped decision evidence")

    plan = DOCS / "implementation-plan"
    weeks = sorted(plan.glob("week-*.md"))
    if len(weeks) != 10 or any(not path.name.startswith(f"week-{i:02d}-") for i, path in enumerate(weeks, 1)):
        raise ValueError("Expected ten sequential prompt files")
    for week, next_week in zip(weeks, weeks[1:]):
        if next_week.name not in week.read_text():
            raise ValueError(f"Missing next-week link: {week}")
    roadmap = (plan / "roadmap.md").read_text()
    planned = set(re.findall(r"`([a-z][A-Za-z]+)`", roadmap))
    if missing := operations - planned:
        raise ValueError(f"Unscheduled API operations: {sorted(missing)}")
    for week in weeks:
        row = next(line for line in roadmap.splitlines() if f"({week.name})" in line)
        assigned = set(re.findall(r"`([a-z][A-Za-z]+)`", row)) & operations
        stated = next(line for line in week.read_text().splitlines() if line.startswith("**API operations**"))
        if assigned != set(re.findall(r"`([a-z][A-Za-z]+)`", stated)):
            raise ValueError(f"Weekly operation ownership drift: {week.name}")

    for path in [ROOT / "README.md", *DOCS.rglob("*.md")]:
        for ref in re.findall(r"\]\(([^)]+)\)", path.read_text()):
            filename = ref.partition("#")[0]
            if filename and "://" not in filename and not (path.parent / filename).exists():
                raise ValueError(f"Broken local link in {path}: {ref}")
    print(f"Verified {len(operations)} API operations, {endpoint_case_count} endpoint fixtures, "
          f"{len(manifests)} manifest fixture pairs, 4 worker stages, and 10 weekly prompts.")


def main():
    api, operations = validate_api()
    validate_shared_enums(api)
    validate_worker()
    validate_docs(api, operations)


if __name__ == "__main__":
    main()
