"""Complete tenant snapshots using an independent Ed25519 signing identity."""

import argparse
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import rfc8785
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from domain import dsse
from domain.artifacts import sha, store_blob
from services.api.database import execute
from services.api.directory import worker_directory
from services.api.reporting import EvidenceDatabase
from services.api.snapshots import PAYLOAD_TYPE, counts_for
from services.worker.replay import validate_manifest


def load_key(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size != 32:
            raise ValueError("Mount an owner-only raw Ed25519 signing key")
        return Ed25519PrivateKey.from_private_bytes(source.read(32))


def sign_snapshot(canonical, expected_digest, key):
    payload = json.loads(canonical)
    validate_manifest(payload, "evidence-snapshot")
    if (sha(canonical) != expected_digest or rfc8785.dumps(payload) != canonical
        or payload["signing_key_id"] != sha(key.public_key().public_bytes_raw())
        or payload["counts"] != counts_for(payload["workloads"], payload["unmapped_repo_ids"], payload["unmapped_workloads"])):
        raise ValueError("Snapshot does not match the signing inputs")
    return rfc8785.dumps(dsse.sign(PAYLOAD_TYPE, canonical, key))


def drain(db, tenant, directory, key, limit=100):
    identity = SimpleNamespace(tenant_id=tenant)
    key_id = sha(key.public_key().public_bytes_raw())
    with db.transaction(identity) as conn:
        rows = execute(conn, """
            SELECT snapshot_id,payload_digest,canonical_payload FROM evidence_snapshot
            WHERE signed_at IS NULL AND payload->>'signing_key_id'=:key
            ORDER BY captured_at,snapshot_id LIMIT :size
        """, key=key_id, size=limit).mappings().all()
    completed = 0
    for row in rows:
        artifact = store_blob(directory, sign_snapshot(bytes(row["canonical_payload"]), row["payload_digest"], key))
        with db.transaction(identity) as conn:
            completed += execute(conn, """
                SELECT complete_evidence_snapshot(:id,:payload,:signature,:artifact)
            """, id=row["snapshot_id"], payload=row["payload_digest"], signature=key_id, artifact=artifact).scalar_one()
    return completed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", type=UUID, required=True)
    parser.add_argument("--limit", type=int, default=100, choices=range(1, 1001), metavar="1..1000")
    args = parser.parse_args()
    key = load_key(os.environ["GRAFT_EVIDENCE_SIGNING_KEY_FILE"])
    directory = Path(os.environ["GRAFT_EVIDENCE_EXPORT_DIRECTORY"])
    db = EvidenceDatabase("graft_signer", os.environ["GRAFT_EVIDENCE_SIGNER_DATABASE_URL"], worker_directory())
    try:
        print({"signed_snapshots": drain(db, args.tenant, directory, key, args.limit)})
    finally:
        db.close()


if __name__ == "__main__":
    main()
