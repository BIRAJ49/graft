"""HTTP surface for signed rollout evidence."""

from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from services.api import inventory, reporting
from services.api.contracts import validate_request
from services.api.evidence_identity import authenticate


def routes(Payload, command):
    router = APIRouter()

    def receive(request, workload_id, payload, *, heartbeat):
        validate_request("Heartbeat" if heartbeat else "Observation", payload)
        identity = authenticate(request.app.state.config, request.headers.get("Authorization"),
                                "reporter", workload_id, payload["generation"])
        with request.app.state.reporter_db.transaction(identity) as conn:
            status, body = reporting.record(conn, identity, workload_id, payload, heartbeat=heartbeat)
        return JSONResponse(body, status_code=status)

    @router.post("/v1/workloads/{id}/observations", status_code=201)
    def observation(request: Request, id: UUID, payload: Payload):
        return receive(request, id, payload, heartbeat=False)

    @router.post("/v1/workloads/{id}/heartbeats")
    def heartbeat(request: Request, id: UUID, payload: Payload):
        return receive(request, id, payload, heartbeat=True)

    @router.put("/v1/workloads/{id}/reporter")
    def handover(request: Request, id: UUID, payload: Payload):
        return command(request, "Handover", payload, f"/v1/workloads/{id}/reporter", 200,
                       lambda c, p: inventory.authorize_workload(c, p, id),
                       lambda c, p, workload: reporting.handover(c, p, workload, payload, request.app.state.config))

    return router
