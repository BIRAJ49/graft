"""Record an administrator's durable request for offboarding."""

from uuid import uuid4

from domain.commands import Problem
from services.api.database import audit, execute


def authorize(config, principal):
    principal.require_admin(recent=True)
    if not config.directory_guard_database_url.get_secret_value():
        raise Problem(503, "offboarding_unavailable", "Configure the independent tenant directory first.")


def request(conn, principal, body):
    existing = execute(conn, "SELECT request_id FROM offboarding_request").scalar_one_or_none()
    if existing is not None:
        return {"request_id": str(existing), "status": "queued"}
    request_id = uuid4()
    execute(conn, """
        INSERT INTO offboarding_request(tenant_id,request_id,requested_by,reason)
        VALUES (:tenant,:id,:actor,:reason)
    """, tenant=principal.tenant_id, id=request_id, actor=principal.actor, reason=body["reason"])
    audit(conn, principal, "tenant.offboarding_requested", {"request_id": str(request_id), "reason": body["reason"]})
    return {"request_id": str(request_id), "status": "queued"}
