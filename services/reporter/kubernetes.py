"""Report a Kubernetes Service's serving OCI digests using a durable revision outbox."""

import argparse
from contextlib import closing
from datetime import UTC, datetime
import http.client
import json
from pathlib import Path
import re
import sqlite3
import subprocess
from urllib.parse import urlsplit
from uuid import UUID

from services.worker.staging import serving_set

IMAGE_REF = re.compile(r"^(?:docker-pullable://)?[A-Za-z0-9./:_-]+@(sha256:[a-f0-9]{64})$")
DNS_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
MAX_SOURCE_BYTES = 16 * 1024 * 1024


def read_kubernetes(context, namespace, *arguments):
    result = subprocess.run(
        ["kubectl", "--context", context, "--namespace", namespace, "--request-timeout=12s",
         "get", *arguments, "-o", "json"],
        check=False, capture_output=True, timeout=16,
    )
    if result.returncode or len(result.stdout) > MAX_SOURCE_BYTES:
        raise ValueError("Kubernetes snapshot is unavailable")
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise ValueError("Expected a Kubernetes object")
    return value


def endpoint_revisions(slices):
    return sorted((item["metadata"]["uid"], item["metadata"]["resourceVersion"]) for item in slices)


def active_artifacts(service_uid, slices, pods, container):
    known = {}
    for pod in pods:
        for status in pod.get("status", {}).get("containerStatuses", []):
            image_id = status.get("imageID", "")
            match = IMAGE_REF.fullmatch(image_id)
            if match:
                known[image_id] = match[1]
    artifacts = serving_set(service_uid, slices, pods, container, known)
    return artifacts if artifacts and len(artifacts) <= 256 else None


def collect(context, namespace, service, container):
    def get(*arguments):
        return read_kubernetes(context, namespace, *arguments)

    def slices():
        return get("endpointslices.discovery.k8s.io", "-l", f"kubernetes.io/service-name={service}")["items"]

    try:
        uid = get("service", service)["metadata"]["uid"]
        before = slices()
        pods = get("pods")["items"]
        after = slices()
        if endpoint_revisions(before) != endpoint_revisions(after) or get("service", service)["metadata"]["uid"] != uid:
            return None
        return active_artifacts(uid, after, pods, container)
    except (ValueError, OSError, KeyError, AttributeError, TypeError, subprocess.TimeoutExpired):
        return None


def form_observation(generation, revision, artifacts):
    return {
        "generation": generation, "revision": revision, "observed_at": datetime.now(UTC).isoformat(),
        "observability": "complete" if artifacts is not None else "unknown",
        "active_artifact_digests": artifacts or [], "evidence_ref": "kubernetes:endpointslices",
    }


def submit(origin, token_path, workload, body):
    url = urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.username is not None
        or url.password is not None or url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("Use the private HTTPS Graft API origin.")
    with token_path.open("rb") as token:
        key = token.read(32769).strip()
    if not re.fullmatch(rb"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", key) or len(key) > 32768:
        raise ValueError("Expected a bounded projected reporter token.")
    conn = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=15)
    try:
        conn.request("POST", f"/v1/workloads/{workload}/observations", body=body, headers={
            "Authorization": "Bearer " + key.decode("ascii"), "Content-Type": "application/json",
        })
        response = conn.getresponse()
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("Unexpected observation receipt")
        return response.status, json.loads(raw)
    finally:
        conn.close()


def transmit(state, workload, generation, scan, send):
    with closing(sqlite3.connect(state, timeout=30)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reporter_outbox (
                workload TEXT, generation INTEGER, revision INTEGER NOT NULL, pending TEXT,
                PRIMARY KEY(workload,generation)
            )
        """)
        conn.execute("BEGIN IMMEDIATE")
        scope = (str(workload), generation)
        previous = conn.execute(
            "SELECT revision,pending FROM reporter_outbox WHERE workload=? AND generation=?", scope,
        ).fetchone()
        if previous is None or previous[1] is None:
            revision = (previous[0] if previous else 0) + 1
            body = json.dumps(form_observation(generation, revision, scan()), separators=(",", ":"))
            if revision > 9_007_199_254_740_991:
                raise ValueError("Rotate the exhausted reporter generation.")
            conn.execute("""
                INSERT INTO reporter_outbox VALUES (?,?,?,?)
                ON CONFLICT (workload,generation) DO UPDATE SET revision=excluded.revision,pending=excluded.pending
            """, (*scope, revision, body))
        else:
            revision, body = previous
        conn.commit()

        # A lost HTTP response leaves the exact serialized observation available for retry.
        status, receipt = send(body)
        if status in (200, 201):
            if (receipt.get("workload_id"), receipt.get("generation"), receipt.get("revision")) != (*scope, revision):
                raise ValueError("The receipt does not match the reporter scope.")
        elif (status, receipt.get("code")) != (409, "stale_observation"):
            raise ValueError(f"Graft rejected the report with HTTP {status}.")
        conn.execute("UPDATE reporter_outbox SET pending=NULL WHERE workload=? AND generation=? AND revision=?",
                     (*scope, revision))
        return {"revision": revision, "accepted": status in (200, 201)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--service", required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--workload", type=UUID, required=True)
    parser.add_argument("--generation", type=int, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--graft-origin", required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.generation <= 9_007_199_254_740_991:
        parser.error("Provide a current reporter generation.")
    if not all(DNS_LABEL.fullmatch(value) for value in (args.namespace, args.service, args.container)):
        parser.error("Use DNS labels for the namespace, Service and container.")
    outcome = transmit(
        args.state, args.workload, args.generation,
        lambda: collect(args.context, args.namespace, args.service, args.container),
        lambda body: submit(args.graft_origin, args.token_file, args.workload, body),
    )
    print(json.dumps(outcome, sort_keys=True))


if __name__ == "__main__":
    main()
