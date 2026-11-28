import json
from uuid import uuid4

import pytest

from services.reporter.kubernetes import active_artifacts, transmit


def test_reporter_requires_manifest_digest_for_serving_container():
    digest = "sha256:" + "a" * 64
    slices = [{"metadata": {"ownerReferences": [{"kind": "Service", "uid": "service"}]},
               "endpoints": [{"targetRef": {"kind": "Pod", "uid": "pod", "name": "orders"},
                              "conditions": {"serving": True, "terminating": True}}]}]
    container = {"name": "app", "imageID": "docker-pullable://example.invalid/orders@" + digest, "state": {"running": {}}}
    pods = [{"metadata": {"uid": "pod", "name": "orders"}, "status": {"containerStatuses": [container]}}]
    assert active_artifacts("service", slices, pods, "app") == [digest]
    container["imageID"] = "containerd://" + digest
    assert active_artifacts("service", slices, pods, "app") is None


def test_reporter_retries_identical_observation_after_lost_response(tmp_path):
    path = tmp_path / "reporter.sqlite3"
    workload = uuid4()
    sent = []

    def send(body):
        sent.append(body)
        receipt = json.loads(body)
        if len(sent) == 1:
            raise OSError("Response interrupted")
        return 201, {"workload_id": str(workload), "generation": 1, "revision": receipt["revision"]}

    with pytest.raises(OSError):
        transmit(path, workload, 1, lambda: None, send)
    assert transmit(path, workload, 1, lambda: pytest.fail("Refetch would change a pending report"), send)["accepted"]
    assert sent[0] == sent[1]
    assert json.loads(sent[0])["observability"] == "unknown"
    assert transmit(path, workload, 1, lambda: ["sha256:" + "a" * 64], send)["revision"] == 2
