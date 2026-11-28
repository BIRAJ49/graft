"""Offline deterministic replay of the bounded, generated fixture migration."""

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from functools import cache
from pathlib import Path

import rfc8785
from jsonschema import Draft202012Validator, ValidationError

from domain.artifacts import read_blob, store_blob
from domain.commands import digest
from services.api.config import ROOT
from services.api.fixtures import POLICY
from services.worker.fixtures import (
    CLIENT_TYPE,
    FIXED,
    LOOKALIKE_PATH,
    OLD,
    SEED_PATHS,
    generate,
    git,
)
from services.worker.pins import (
    DEPENDENCY_PLUGIN,
    SETTINGS,
    enroll,
    file_sha,
    load_lock,
    maven_run,
    require,
    tool_environment,
    unpack,
    verify_versions,
)


@cache
def manifest_validator(schema):
    document = json.loads(
        (ROOT / "docs/contracts/manifests" / (schema + ".schema.json")).read_text()
    )
    return Draft202012Validator(document)


def validate_manifest(value, schema):
    try:
        manifest_validator(schema).validate(value)
    except ValidationError as error:
        raise ValueError(f"Invalid {schema} manifest") from error


def store(root, value, schema=None):
    if schema:
        validate_manifest(value, schema)
    return store_blob(root, rfc8785.dumps(value))


def read_object(output, key):
    return json.loads(read_blob(output, key))


def cache_artifacts(cache):
    result = []
    for p in sorted(cache.rglob("*")):
        if p.suffix not in (".pom", ".jar"):
            continue
        parts = p.relative_to(cache).parts
        group, artifact, version = ".".join(parts[:-3]), parts[-3], parts[-2]
        prefix = artifact + "-" + version
        if not p.stem.startswith(prefix):
            raise RuntimeError("Unexpected artifact name: " + p.name)
        classifier = p.stem[len(prefix) :].lstrip("-")
        result.append(
            dict(
                coordinate=group + ":" + artifact,
                resolved_version=version,
                kind="pom"
                if p.suffix == ".pom"
                else ("plugin" if artifact.endswith("-plugin") else "jar"),
                mirror_id="fixture-local" if group == "example" else "central",
                digest=file_sha(p),
                packaging=p.suffix[1:],
                **({"classifier": classifier} if classifier else {}),
            )
        )
    return result


def dependency_index(path, cache, settings, maven, java):
    # Maven resolves the effective reactor; the declaration path is known for this bounded fixture.
    log = require(
        maven_run(
            maven,
            java,
            path,
            cache,
            settings,
            "-o",
            "-Pci",
            f"{DEPENDENCY_PLUGIN}:tree",
        )
    )
    modules = {"billing": [], "ledger": []}
    module = None
    for line in log.splitlines():
        match = re.search(r"@ (billing|ledger) ---", line)
        if match:
            module = match[1]
        if re.search(r"@ [^ ]+ ---", line) and not match:
            module = None
        match = re.match(
            r"\[INFO\] ([| +\\-]+) ([\w.-]+):([\w.-]+):([\w.-]+):(?:([\w.-]+):)?([\w.-]+):(compile|test|runtime|provided|system)$",
            line,
        )
        if match and module:
            indent, group, artifact, _, _, version, scope = match.groups()
            direct = len(indent.strip()) <= 2 and len(indent) <= 3
            coordinate = group + ":" + artifact
            modules[module].append(
                dict(
                    coordinate=coordinate,
                    resolved_version=version,
                    declared_in="billing/pom.xml",
                    scope=scope,
                    resolution_kind="managed"
                    if coordinate == "example:client"
                    else ("direct" if direct else "transitive"),
                )
            )
    if not any(d["coordinate"] == "example:client" for d in modules["billing"]):
        raise RuntimeError("Maven did not resolve fixture client")
    return modules


def typed_site(s):
    resolved = s["status"] != "unresolved_type_attribution"
    roles = [s["role"]] if s["role"] else []
    arg = dict(
        index=0,
        expression_kind="identifier" if s["argument"] else "other",
        resolved_type="java.lang.String" if resolved else "unknown",
        role_tags=roles,
        provenance_digest=digest(s),
    )
    return dict(
        path=s["path"],
        symbol=s["symbol"],
        receiver_type=s["receiver_type"],
        signature=s["signature"],
        enclosing_symbol=s["symbol"],
        arguments=[arg],
        in_scope_symbols=[
            dict(
                symbol=s["argument"],
                resolved_type="java.lang.String",
                origin="parameter",
                role_tags=roles,
                provenance_digest=digest(s),
            )
        ]
        if roles
        else [],
        control_flow_guards=[],
        context_complete=bool(roles),
    )


def baseline(output, tool):
    score = store(
        output,
        dict(
            environment="synthetic-local",
            expected=["applicable", "needs_review", "already_fixed", "needs_review"],
        ),
    )
    manifest = dict(
        version=1,
        purpose="rule_baseline",
        engine_artifact_digest=tool,
        feature_schema_digest=file_sha(
            ROOT / "docs/contracts/manifests/index-manifest.schema.json"
        ),
        tool_digest=tool,
        evaluation_scorecard_digest=score,
        operation_families=["replace_method", "update_maven_property"],
    )
    return manifest, store(output, manifest, "model-bundle")


def replay(output, maven, java, *, tenant_policy=POLICY, engine_bundle=None):
    output.mkdir(parents=True, exist_ok=True)
    lock = load_lock(output, maven, java)
    profile = store(output, lock["profile"], "build-profile")
    package = store(output, lock["package_policy"], "package-policy")
    policy = store(output, tenant_policy)
    with tempfile.TemporaryDirectory(prefix="graft-replay-") as tmp:
        root = Path(tmp)
        settings = root / "settings.xml"
        settings.write_text(SETTINGS)

        def mvn(path, cache, *args):
            return maven_run(maven, java, path, cache, settings, "-o", *args)

        worker = root / "worker"
        shutil.copytree(
            ROOT / "services/java-worker",
            worker,
            ignore=shutil.ignore_patterns("target"),
        )
        wc = root / "worker-cache"
        unpack(output, lock["caches"]["worker"], wc)
        verify_versions(maven, java, worker, wc, settings)
        require(
            mvn(
                worker,
                wc,
                "test",
                f"{DEPENDENCY_PLUGIN}:build-classpath",
                "-Dmdep.outputFile=target/classpath.txt",
            )
        )
        cp = (
            str(worker / "target/classes")
            + os.pathsep
            + (worker / "target/classpath.txt").read_text().strip()
        )
        tool = store(
            output,
            dict(
                evaluator="fixture-typed-rename-v2",
                source={
                    str(p.relative_to(ROOT)): file_sha(p)
                    for p in [
                        ROOT / "services/worker/replay.py",
                        ROOT / "services/worker/pins.py",
                        ROOT / "services/worker/fixtures.py",
                        ROOT / "services/java-worker/pom.xml",
                        ROOT
                        / "services/java-worker/src/main/java/com/graft/worker/TypedCalls.java",
                    ]
                },
                worker_cache=lock["caches"]["worker"],
                profile=profile,
            ),
        )
        _, expected_engine = baseline(output, tool)
        if engine_bundle is not None and engine_bundle != expected_engine:
            raise RuntimeError("Campaign engine does not match enrolled baseline")
        engine_bundle = expected_engine
        repos = generate(root / "repos")
        caches = {}
        for v in (OLD, FIXED):
            caches[v] = root / ("index-cache-" + v)
            unpack(output, lock["caches"][v], caches[v])

        def sites(path, v, mode="index"):
            report = root / "sites.json"
            result = subprocess.run(
                [
                    java,
                    f"-Duser.home={root}",
                    "-cp",
                    cp,
                    "com.graft.worker.TypedCalls",
                    mode,
                    str(path),
                    str(caches[v] / f"example/client/{v}/client-{v}.jar"),
                    CLIENT_TYPE,
                    "forTenant",
                    "scopedTo",
                    str(report),
                ],
                cwd=root,
                env=tool_environment(java, root),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=90,
            )
            require(result)
            return json.loads(report.read_text())

        def index(path, rid, commit, v, raw, reviewed=None, missing=False):
            deps = (
                dependency_index(path, caches[v], settings, maven, java)
                if not missing
                else {}
            )
            modules = []
            for mod in ("billing", "ledger"):
                found = [s for s in raw if s["path"].split("/")[0] == mod]
                unresolved = [
                    s["path"]
                    for s in found
                    if s["status"] == "unresolved_type_attribution"
                ]
                modules.append(
                    dict(
                        name=mod,
                        dependencies=deps.get(mod, []),
                        sites=[typed_site(s) for s in found],
                        status="unresolved_dependency"
                        if missing
                        else (
                            "unresolved_type_attribution" if unresolved else "resolved"
                        ),
                        unresolved_paths=sorted(set(unresolved))
                        if not missing
                        else [mod + "/pom.xml"],
                    )
                )
            if (
                not missing
                and next(
                    d["resolved_version"]
                    for d in deps["billing"]
                    if d["coordinate"] == "example:client"
                )
                != v
            ):
                raise RuntimeError(
                    "Resolved Maven dependency differs from index classpath"
                )
            value = dict(
                version=1,
                repo_id=rid,
                source_sha=commit,
                tool_digest=tool,
                build_profile=profile,
                reactor_root=".",
                modules=modules,
            )
            if reviewed:
                value["reviewed_changes"] = reviewed
            return store(output, value, "index-manifest")

        billing, before, after = repos[101]
        git(billing, "checkout", "--detach", before)
        old_sites = sites(billing, OLD)
        old_index = index(billing, 101, before, OLD, old_sites)
        git(billing, "checkout", "--detach", after)
        new_sites = sites(billing, FIXED)
        if (
            len(old_sites) != 1
            or len(new_sites) != 1
            or old_sites[0]["status"] != "attributed"
            or new_sites[0]["status"] != "attributed"
            or old_sites[0]["signature"] != "forTenant(java.lang.String)"
            or new_sites[0]["signature"] != "scopedTo(java.lang.String)"
        ):
            raise RuntimeError("Reviewed seed does not establish bounded migration")
        reviewed = [
            dict(
                site_symbol=old_sites[0]["symbol"],
                before_signature=old_sites[0]["signature"],
                after_signature=new_sites[0]["signature"],
                argument_roles=["tenant_id"],
                change_evidence=digest([old_sites, new_sites]),
            )
        ]
        new_index = index(billing, 101, after, FIXED, new_sites, reviewed)
        seed = store(
            output,
            dict(
                before=before,
                after=after,
                before_index=old_index,
                after_index=new_index,
                selection=store(
                    output, dict(version=1, paths=list(SEED_PATHS)), "seed-selection"
                ),
                old_version=OLD,
                new_version=FIXED,
                diff=git(billing, "diff", before, after),
                tool=tool,
            ),
        )
        results = []

        def plan(base, idx, ops, abstentions=()):
            return store(
                output,
                dict(
                    version=1,
                    seed_index=new_index,
                    target_index=idx,
                    base_sha=base,
                    engine_kind="rule_baseline",
                    engine_bundle=engine_bundle,
                    policy_digest=policy,
                    tool_digest=tool,
                    operations=ops,
                    validation=["compile", "unit", "behavior"],
                    abstentions=list(abstentions),
                ),
                "edit-plan",
            )

        def build(path, label, base, v, edit=None):
            cache = root / ("build-cache-" + label)
            archive = lock["caches"][v]
            unpack(output, archive, cache)
            git(path, "add", "-A")
            tree = git(path, "write-tree")
            deps = store(
                output,
                dict(
                    version=1,
                    source_sha=base,
                    build_profile=profile,
                    package_policy=package,
                    maven_distribution=lock["profile"]["maven_distribution"],
                    cache_archive=archive,
                    artifacts=cache_artifacts(cache),
                    input_kind="candidate" if edit else "checkout",
                    build_tree_sha=tree,
                    **({"edit_plan": edit} if edit else {}),
                ),
                "resolved-dependencies",
            )
            for module in ("billing", "ledger"):
                shutil.rmtree(path / module / "target", ignore_errors=True)
            result = mvn(path, cache, "-Pci", "package")
            normalized = result.stdout.replace(str(root), "<replay>")
            compiler_failure = (
                "cannot find symbol" in normalized and "forTenant" in normalized
            )
            # Stable semantic report; raw timing is deliberately excluded from content identities.
            test_path = (
                path
                / "billing/target/surefire-reports/TEST-example.service.CallsTest.xml"
            )
            tests = None
            if test_path.exists():
                suite = ET.parse(test_path).getroot()
                tests = {
                    k: int(suite.get(k, "0"))
                    for k in ("tests", "failures", "errors", "skipped")
                }
            passed = result.returncode == 0 and tests == {
                "tests": 1,
                "failures": 0,
                "errors": 0,
                "skipped": 0,
            }
            report = store(
                output,
                dict(
                    status="passed" if passed else "failed",
                    compiler_failure=compiler_failure,
                    tests=tests,
                    diagnostics=[
                        line
                        for line in normalized.splitlines()
                        if (
                            "cannot find symbol" in line
                            or "symbol:" in line
                            or "location:" in line
                        )
                    ],
                ),
            )
            checks = [
                dict(
                    name="compile",
                    result="passed"
                    if passed
                    else ("failed" if compiler_failure else "unresolved"),
                    report=report,
                )
            ]
            checks.extend(
                dict(name=n, result="passed" if passed else "unresolved", report=report)
                for n in ("unit", "behavior")
            )
            verification = store(
                output,
                dict(
                    version=1,
                    base_sha=base,
                    tested_tree_sha=tree,
                    build_profile=profile,
                    tool_digest=tool,
                    policy_digest=policy,
                    build_mode="candidate" if edit else "base_comparison",
                    checks=checks,
                    scope_complete=passed,
                    dependency_manifest=deps,
                    **({"edit_plan": edit} if edit else {}),
                ),
                "validation-manifest",
            )
            out = dict(
                status="passed" if passed else "failed",
                dependency_manifest=deps,
                tree=tree,
                log=report,
                compiler_failure=compiler_failure,
                verification=verification,
            )
            if passed:
                for field, artifact in (
                    ("packaged_output", path / "billing/target/billing-1.jar"),
                    ("runtime_client", cache / f"example/client/{v}/client-{v}.jar"),
                ):
                    out[field] = store_blob(output, artifact.read_bytes())
            return out

        for rid in (102, 103, 104, 105):
            path, base, _ = repos[rid]
            v = FIXED if rid == 104 else OLD
            raw = sites(path, v) if rid != 105 else []
            idx = index(path, rid, base, v, raw, missing=rid == 105)
            evidence = dict(
                repo_id=rid,
                base_sha=base,
                seed=seed,
                tool=tool,
                sites=raw,
                builds={},
                index=idx,
                build_profile=profile,
                modules=lock["profile"]["modules"],
            )
            reason = None
            if rid == 105:
                decision, reason = "needs_review", "unresolved_dependency"
            elif any(s["status"] != "attributed" for s in raw) or not raw:
                decision, reason = (
                    "needs_review",
                    next(
                        (s["status"] for s in raw if s["status"] != "attributed"),
                        "unsupported_operation",
                    ),
                )
            elif rid == 104:
                evidence["builds"]["base"] = build(path, "reporting", base, v)
                decision = (
                    "already_fixed"
                    if evidence["builds"]["base"]["status"] == "passed"
                    and all(s["signature"] == "scopedTo(java.lang.String)" for s in raw)
                    else "needs_review"
                )
                if decision == "needs_review":
                    reason = "unsupported_operation"
            else:
                evidence["builds"]["base"] = build(path, "orders-base", base, OLD)
                op = dict(
                    kind="update_maven_property",
                    path="pom.xml",
                    property="client.version",
                    old_version=OLD,
                    new_version=FIXED,
                )
                version_plan = plan(base, idx, [op])
                edit = plan(
                    base,
                    idx,
                    [op]
                    + [
                        dict(
                            kind="replace_method",
                            site={
                                k: s[k]
                                for k in (
                                    "path",
                                    "symbol",
                                    "receiver_type",
                                    "signature",
                                )
                            },
                            replacement="scopedTo",
                        )
                        for s in raw
                    ],
                )
                evidence["edit_plan"] = edit
                pom = path / "pom.xml"
                original = pom.read_text()
                tag = f"<client.version>{OLD}</client.version>"
                if original.count(tag) != 1:
                    raise RuntimeError("Unexpected Maven property")
                pom.write_text(
                    original.replace(tag, f"<client.version>{FIXED}</client.version>")
                )
                evidence["builds"]["version_only"] = build(
                    path, "orders-version", base, FIXED, version_plan
                )
                lookalike = (path / LOOKALIKE_PATH).read_bytes()
                sites(path, OLD, "rename")
                if (path / LOOKALIKE_PATH).read_bytes() != lookalike:
                    raise RuntimeError("Unrelated receiver changed")
                evidence["builds"]["transferred"] = build(
                    path, "orders-transferred", base, FIXED, edit
                )
                evidence["diff"] = git(path, "diff", "HEAD")
                fixed_sites = sites(path, FIXED)
                if len(fixed_sites) != len(raw) or any(
                    s["status"] != "attributed"
                    or s["signature"] != "scopedTo(java.lang.String)"
                    for s in fixed_sites
                ):
                    raise RuntimeError("Transferred source fails positive evaluator")
                git(path, "commit", "-qm", "Deterministic candidate")
                candidate = git(path, "rev-parse", "HEAD")
                evidence["fixed_index"] = index(
                    path, rid, candidate, FIXED, fixed_sites
                )
                b = evidence["builds"]
                decision = (
                    "applicable"
                    if b["base"]["status"] == "passed"
                    and b["version_only"]["status"] == "failed"
                    and b["version_only"]["compiler_failure"]
                    and b["transferred"]["status"] == "passed"
                    else "needs_review"
                )
                if decision == "needs_review":
                    reason = "unsupported_operation"
            if reason:
                evidence["edit_plan"] = plan(
                    base,
                    idx,
                    [],
                    [
                        dict(
                            module="billing",
                            reason=reason,
                            evidence_digest=idx,
                            **{k: s[k] for k in ("path", "symbol") if k in s},
                        )
                        for s in raw or [{}]
                    ],
                )
            evidence.update(decision=decision, reason=reason)
            results.append({**evidence, "evidence_digest": store(output, evidence)})
        return dict(
            seed_before=before,
            seed_after=after,
            seed=seed,
            tool=tool,
            targets=results,
            environment="synthetic-local",
            profile=profile,
            package_policy=package,
            policy=policy,
            engine_bundle=engine_bundle,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--maven", required=True)
    parser.add_argument("--java", required=True)
    parser.add_argument("--enroll", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    if args.enroll:
        enroll(output, args.maven, args.java)
    result = replay(output, args.maven, args.java)
    print(json.dumps(result, indent=2))
    if [t["decision"] for t in result["targets"]] != [
        "applicable",
        "needs_review",
        "already_fixed",
        "needs_review",
    ]:
        raise SystemExit("Synthetic acceptance failed")


if __name__ == "__main__":
    main()
