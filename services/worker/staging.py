"""Local OCI package/serving proof replay; does not deploy or grant production coverage.

The deliberately narrow single-layer fixture layout is not a runnable application image.
Live staging must use a qualified builder, runnable image and authenticated observer.
"""

import argparse
import base64
import io
import json
import tarfile
from pathlib import Path

import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from domain.artifacts import read_blob, sha, store_blob
from services.worker.replay import read_object, store, validate_manifest


def fixture_image(output, build):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, key in (
            ("app/billing.jar", build["packaged_output"]),
            ("app/client.jar", build["runtime_client"]),
        ):
            data = read_blob(output, key)
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    layer = stream.getvalue()
    layer_digest = store_blob(output, layer)
    config = rfc8785.dumps(
        dict(
            architecture="arm64",
            os="linux",
            rootfs=dict(type="layers", diff_ids=[layer_digest]),
            config={},
        )
    )
    config_digest = store_blob(output, config)
    manifest = dict(
        schemaVersion=2,
        mediaType="application/vnd.oci.image.manifest.v1+json",
        config=dict(
            mediaType="application/vnd.oci.image.config.v1+json",
            digest=config_digest,
            size=len(config),
        ),
        layers=[
            dict(
                mediaType="application/vnd.oci.image.layer.v1.tar",
                digest=layer_digest,
                size=len(layer),
            )
        ],
    )
    return store(output, manifest)


def inspect_image(output, subject):
    manifest = read_object(output, subject)
    if (
        manifest.get("schemaVersion") != 2
        or manifest.get("mediaType") != "application/vnd.oci.image.manifest.v1+json"
        or len(manifest.get("layers", [])) != 1
    ):
        raise ValueError("Unsupported OCI fixture layout")

    def checked(desc, media_type):
        if desc["mediaType"] != media_type:
            raise ValueError("OCI descriptor media type mismatch")
        data = read_blob(output, desc["digest"])
        if len(data) != desc["size"]:
            raise ValueError("OCI descriptor size mismatch")
        return data

    config = json.loads(
        checked(manifest["config"], "application/vnd.oci.image.config.v1+json")
    )
    layer = checked(manifest["layers"][0], "application/vnd.oci.image.layer.v1.tar")
    if config["rootfs"]["type"] != "layers" or config["rootfs"]["diff_ids"] != [
        sha(layer)
    ]:
        raise ValueError("OCI uncompressed layer mismatch")
    if config.get("os") != "linux" or config.get("architecture") != "arm64":
        raise ValueError("Unsupported fixture platform")
    files = {}
    with tarfile.open(fileobj=io.BytesIO(layer), mode="r:") as tar:
        for member in tar:
            if (
                member.name not in ("app/billing.jar", "app/client.jar")
                or not member.isfile()
                or member.name in files
            ):
                raise ValueError("Unexpected fixture layer member")
            files[member.name] = sha(tar.extractfile(member).read())
    if set(files) != {"app/billing.jar", "app/client.jar"}:
        raise ValueError("Incomplete package")
    return files


def statement(output, subject, source, build, profile):
    value = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [
            {"name": "oci://fixture.invalid/orders", "digest": {"sha256": subject[7:]}}
        ],
        "predicateType": "https://slsa.dev/provenance/v1",
        "predicate": {
            "buildDefinition": {
                "buildType": "https://graft.example.invalid/build/fixture-v1",
                "externalParameters": {
                    "repository": "https://graft.example.invalid/orders",
                    "ref": "refs/heads/main",
                    "module": "billing",
                    "build_profile": profile,
                    "container_path": "/app/billing.jar",
                },
                "internalParameters": {"build_tree_sha": build["tree"]},
                "resolvedDependencies": [
                    {
                        "name": "source",
                        "uri": "https://graft.example.invalid/orders",
                        "digest": {"gitCommit": source},
                    },
                    {
                        "name": "maven-output",
                        "uri": "https://graft.example.invalid/output",
                        "digest": {"sha256": build["packaged_output"][7:]},
                    },
                    {
                        "name": "resolved-dependencies",
                        "uri": "https://graft.example.invalid/dependencies",
                        "digest": {"sha256": build["dependency_manifest"][7:]},
                    },
                ],
            },
            "runDetails": {
                "builder": {
                    "id": "https://graft.example.invalid/builder/local-fixture"
                },
                "metadata": {"invocationId": build["tree"]},
            },
        },
    }
    return value, store(output, value, "maven-oci-build")


PAYLOAD_TYPE = "application/vnd.in-toto+json"


def _pae(payload):
    mime = PAYLOAD_TYPE.encode("ascii")
    return b" ".join(
        (b"DSSEv1", str(len(mime)).encode(), mime, str(len(payload)).encode(), payload)
    )


def sign_statement(output, statement, signer):
    payload = rfc8785.dumps(statement)
    return store(
        output,
        {
            "payloadType": PAYLOAD_TYPE,
            "payload": base64.b64encode(payload).decode("ascii"),
            "signatures": [
                {
                    "keyid": sha(signer.public_key().public_bytes_raw()),
                    "sig": base64.b64encode(signer.sign(_pae(payload))).decode("ascii"),
                }
            ],
        },
    )


def verify_statement(output, receipt, public_key):
    envelope = read_object(output, receipt)
    key_id = sha(public_key.public_bytes_raw())
    if envelope["payloadType"] != PAYLOAD_TYPE or len(envelope["signatures"]) != 1:
        raise ValueError("Unexpected fixture envelope")
    signature = envelope["signatures"][0]
    if signature["keyid"] != key_id:
        raise ValueError("Untrusted fixture signer")
    payload = base64.b64decode(envelope["payload"], validate=True)
    public_key.verify(base64.b64decode(signature["sig"], validate=True), _pae(payload))
    statement = json.loads(payload)
    if rfc8785.dumps(statement) != payload:
        raise ValueError("Statement bytes are not canonical")
    validate_manifest(statement, "maven-oci-build")
    return statement


def assess(
    output, subject, receipt, public_key, build, expected_source, profile, fixed
):
    """Return unknown on package, dependency, source or subject mismatch."""
    try:
        statement_obj = verify_statement(output, receipt, public_key)
        defs = statement_obj["predicate"]["buildDefinition"]
        if statement_obj["subject"][0]["digest"]["sha256"] != subject[7:]:
            return "unknown"
        deps = {d["name"]: d["digest"] for d in defs["resolvedDependencies"]}
        manifest = read_object(output, build["dependency_manifest"])
        files = inspect_image(output, subject)
        if (
            deps["source"]["gitCommit"] != expected_source
            or defs["externalParameters"]["build_profile"] != profile
            or defs["buildType"] != "https://graft.example.invalid/build/fixture-v1"
            or defs["externalParameters"]["repository"]
            != "https://graft.example.invalid/orders"
            or defs["externalParameters"]["ref"] != "refs/heads/main"
            or statement_obj["predicate"]["runDetails"]["builder"]["id"]
            != "https://graft.example.invalid/builder/local-fixture"
            or defs["externalParameters"]["module"] != "billing"
            or defs["externalParameters"]["container_path"] != "/app/billing.jar"
            or defs["internalParameters"]["build_tree_sha"] != build["tree"]
            or deps["resolved-dependencies"]["sha256"]
            != build["dependency_manifest"][7:]
            or manifest["build_tree_sha"] != build["tree"]
            or manifest["build_profile"] != profile
            or files["app/billing.jar"] != build["packaged_output"]
            or deps["maven-output"]["sha256"] != build["packaged_output"][7:]
            or files["app/client.jar"] != build["runtime_client"]
        ):
            return "unknown"
        version = "4.2.1" if fixed else "4.2.0"
        if not any(
            a["coordinate"] == "example:client"
            and a["resolved_version"] == version
            and a["digest"] == files["app/client.jar"]
            for a in manifest["artifacts"]
        ):
            return "unknown"
        return "present" if fixed else "absent"
    except (
        InvalidSignature,
        ValueError,
        KeyError,
        OSError,
        TypeError,
        AttributeError,
        tarfile.TarError,
    ):
        return "unknown"


def serving_set(service_uid, slices, pods, container, known, *, complete=True):
    """Conservative fixture adapter for named containers and EndpointSlice Pod UIDs."""
    if not complete:
        return None
    by_uid = {p["metadata"]["uid"]: p for p in pods}
    if len(by_uid) != len(pods):
        return None
    active = set()
    if not slices:
        return None
    for sl in slices:
        if not any(
            o.get("kind") == "Service" and o.get("uid") == service_uid
            for o in sl["metadata"].get("ownerReferences", [])
        ):
            return None
        for ep in sl.get("endpoints", []):
            conditions = ep.get("conditions", {})
            serving = conditions.get("serving")
            ready = conditions.get("ready")
            terminating = conditions.get("terminating", False)
            if any(
                value is not None and type(value) is not bool
                for value in (serving, ready, terminating)
            ):
                return None
            if serving is False and ready is True:
                return None
            if serving is False or (
                serving is None and ready is False and not terminating
            ):
                continue
            if serving is not True and not (ready is True and not terminating):
                return None
            ref = ep.get("targetRef", {})
            pod = by_uid.get(ref.get("uid"))
            if (
                ref.get("kind") != "Pod"
                or not pod
                or ref.get("name") != pod["metadata"].get("name")
            ):
                return None
            matches = [
                c
                for c in pod.get("status", {}).get("containerStatuses", [])
                if c.get("name") == container
            ]
            if len(matches) != 1 or "running" not in matches[0].get("state", {}):
                return None
            image = matches[0].get("imageID")
            if image not in known:
                return None
            active.add(known[image])
    return sorted(active) if active else None


def replay_staging(output, result):
    """Use actual offline Maven artifacts but fictional EndpointSlice/Pod observations."""
    orders = next(t for t in result["targets"] if t["repo_id"] == 102)
    base = orders["builds"]["base"]
    fixed = orders["builds"]["transferred"]
    fixed_source = read_object(output, orders["fixed_index"])["source_sha"]
    old_image = fixture_image(output, base)
    fixed_image = fixture_image(output, fixed)
    # A distinct image with fixed checkout statement but stale app output and new runtime jar.
    stale_image = fixture_image(
        output, {**fixed, "packaged_output": base["packaged_output"]}
    )
    assessments = {}
    signer = Ed25519PrivateKey.generate()
    for name, subject, source, build, is_fixed in (
        ("old", old_image, orders["base_sha"], base, False),
        ("fixed", fixed_image, fixed_source, fixed, True),
        ("stale", stale_image, fixed_source, fixed, True),
    ):
        payload, receipt = statement(output, subject, source, build, result["profile"])
        signed = sign_statement(output, payload, signer)
        status = assess(
            output,
            subject,
            signed,
            signer.public_key(),
            build,
            source,
            result["profile"],
            is_fixed,
        )
        assessments[subject] = dict(
            name=name,
            status=status,
            statement=receipt,
            signature=signed,
            packaged_output=build["packaged_output"],
            dependency_manifest=build["dependency_manifest"],
        )
    if [
        assessments[image]["status"] for image in (old_image, fixed_image, stale_image)
    ] != ["absent", "present", "unknown"]:
        raise RuntimeError("Packaged image proof failed")

    service = "fixture-service"
    known = {f"docker-pullable://fixture.invalid/orders@{s}": s for s in assessments}
    cases = []
    was_fixed = False
    scenarios = [
        ("old_only", [old_image], True, False),
        ("canary", [old_image, fixed_image], True, False),
        ("terminating_old", [old_image, fixed_image], True, True),
        ("full_rollout", [fixed_image], True, False),
        ("lost_watch", [], False, False),
        ("relist", [fixed_image], True, False),
        ("rollback", [old_image], True, False),
        ("stale_package", [stale_image], True, False),
    ]
    for revision, (name, images, complete, terminating) in enumerate(scenarios, 1):
        pods = []
        endpoints = []
        for i, subject in enumerate(images):
            uid = f"pod-{i}"
            pods.append(
                dict(
                    metadata=dict(uid=uid, name=uid),
                    status=dict(
                        containerStatuses=[
                            dict(
                                name="app",
                                imageID=f"docker-pullable://fixture.invalid/orders@{subject}",
                                state={"running": {}},
                            )
                        ]
                    ),
                )
            )
            endpoints.append(
                dict(
                    targetRef=dict(kind="Pod", uid=uid, name=uid),
                    conditions=dict(
                        serving=True,
                        ready=not (terminating and i == 0),
                        terminating=terminating and i == 0,
                    ),
                )
            )
        slices = [
            dict(
                metadata=dict(ownerReferences=[dict(kind="Service", uid=service)]),
                endpoints=endpoints,
            )
        ]
        active = serving_set(service, slices, pods, "app", known, complete=complete)
        states = {assessments[s]["status"] for s in active or []}
        if not active or "unknown" in states:
            status = "unknown"
        elif states == {"present"}:
            status = "fixed"
            was_fixed = True
        elif states == {"present", "absent"}:
            status = "partial"
        else:
            status = "regressed" if was_fixed else "pending"
        receipt = dict(
            environment="synthetic-local-not-staging",
            revision=revision,
            scenario=name,
            complete=active is not None,
            active_artifact_digests=active or [],
            status=status,
            observations=store(
                output, dict(slices=slices, pods=pods, watch_complete=complete)
            ),
        )
        cases.append({**receipt, "proof_digest": store(output, receipt)})
    expected = [
        "pending",
        "partial",
        "partial",
        "fixed",
        "unknown",
        "fixed",
        "regressed",
        "unknown",
    ]
    if [c["status"] for c in cases] != expected:
        raise RuntimeError("Serving replay failed")
    return dict(
        environment="synthetic-local-not-staging",
        assessments=assessments,
        cases=cases,
        live_gate="open",
        limitations=[
            "Static single-layer OCI fixture; no runnable image, registry, cluster or qualified builder"
        ],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    result = replay_staging(output, json.loads(args.result.read_text()))
    (output / "staging-fixture.json").write_text(json.dumps(result, indent=2))
    print(
        json.dumps(
            {
                "environment": result["environment"],
                "cases": [(c["scenario"], c["status"]) for c in result["cases"]],
                "live_gate": "open",
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
