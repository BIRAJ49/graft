"""Verify a downloaded DSSE export against separately trusted public key metadata."""

import argparse
import json
from pathlib import Path

import rfc8785
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from adapters import oidc
from domain import dsse
from domain.artifacts import sha
from services.api.snapshots import PAYLOAD_TYPE, counts_for
from services.worker.replay import validate_manifest


def verify_export(envelope, keys, expected_digest=None):
    key_id = envelope["signatures"][0]["keyid"]
    matching = [key for key in keys if key["kid"] == key_id and key["status"] in ("active", "retired")]
    if len(matching) != 1:
        raise ValueError("Unknown, ambiguous or revoked evidence key")
    key = Ed25519PublicKey.from_public_bytes(oidc.unb64(matching[0]["x"]))
    canonical = dsse.verify(envelope, PAYLOAD_TYPE, key)
    payload = json.loads(canonical)
    validate_manifest(payload, "evidence-snapshot")
    if (payload["signing_key_id"] != key_id or rfc8785.dumps(payload) != canonical
        or (expected_digest and sha(canonical) != expected_digest)
        or payload["counts"] != counts_for(payload["workloads"], payload["unmapped_repo_ids"], payload["unmapped_workloads"])):
        raise ValueError("Invalid signed snapshot")
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("trusted_keys", type=Path)
    parser.add_argument("--digest")
    args = parser.parse_args()
    with args.export.open("rb") as export:
        data = export.read(32 * 1024 * 1024 + 1)
    with args.trusted_keys.open("rb") as keys:
        trusted = keys.read(1024 * 1024 + 1)
    if len(data) > 32 * 1024 * 1024 or len(trusted) > 1024 * 1024:
        raise ValueError("Export or key metadata exceeds the size limit")
    payload = verify_export(json.loads(data), json.loads(trusted)["keys"], args.digest)
    print(json.dumps({key: payload[key] for key in ("snapshot_id", "campaign_id", "counts")}, sort_keys=True))


if __name__ == "__main__":
    main()
