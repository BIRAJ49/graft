"""Tenant catalog and separate release-operator approval boundary."""
import json
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from uuid import UUID
from sqlalchemy import create_engine
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import rfc8785
from domain.commands import Problem,digest,forbidden,not_found
from services.api.database import execute,audit
from services.api.config import postgres_url
from services.api.workflow import clean
from services.worker.replay import read_object,store
from domain.artifacts import read_blob
from adapters.oidc import verify,unb64

FIELDS="purpose,bundle_digest,approved_at,withdrawn_at,operation_families"

def listing(c,p,page,limit):
    if p.role not in ("admin","campaign_owner"):raise forbidden()
    pos=page.position or ["",""]
    rows=execute(c,f"""SELECT {FIELDS} FROM bundle_approval WHERE (purpose,bundle_digest::text)>(:purpose,:key)
      ORDER BY purpose,bundle_digest LIMIT :size""",purpose=pos[0],key=pos[1],size=limit+1).mappings()
    return page.result([clean(r) for r in rows],limit,lambda x:[x["purpose"],x["bundle_digest"]])

def operator(request):
    cfg=request.app.state.config
    if not cfg.release_operator_database_url.get_secret_value() or not cfg.release_operator_jwks or not cfg.release_operator_bindings or not cfg.release_operator_issuer or not cfg.release_operator_audience:
        raise Problem(503,"operator_unavailable","Release operator is not configured.")
    try:
        scheme,token=request.headers.get("Authorization","").split(" ",1)
        if scheme.lower()!="bearer":raise ValueError()
        sub=verify(token,cfg.release_operator_jwks,cfg.release_operator_issuer,cfg.release_operator_audience,None)
        claims=json.loads(unb64(token.split(".")[1]))
        tenant=UUID(claims["tenant_id"])
        if cfg.release_operator_bindings.get(sub)!=tenant:raise ValueError()
    except Exception:raise Problem(401,"operator_unauthorized","Valid tenant-bound release operator required.") from None
    return SimpleNamespace(tenant_id=tenant,actor=digest([cfg.release_operator_issuer,sub]))

@contextmanager
def transaction(cfg,p,directory=None):
    e=create_engine(postgres_url(cfg.release_operator_database_url.get_secret_value()))
    try:
        fence = directory.guard(p.tenant_id) if directory is not None else nullcontext()
        with fence, e.begin() as c:
            safe=execute(c,"""SELECT NOT(rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
              AND pg_has_role(current_user,'graft_approver','MEMBER')
              AND NOT pg_has_role(current_user,'graft_command','MEMBER')
              AND NOT pg_has_role(current_user,'graft_worker','MEMBER')
              AND NOT pg_has_role(current_user,(SELECT nspowner FROM pg_namespace WHERE nspname='graft'),'MEMBER')
              FROM pg_roles WHERE rolname=current_user""").scalar_one()
            if not safe:raise Problem(503,"operator_unavailable","Dedicated limited approver login required.")
            c.exec_driver_sql("SET LOCAL ROLE graft_approver")
            c.exec_driver_sql("SET LOCAL search_path TO graft,pg_catalog")
            execute(c,"SELECT set_config('graft.tenant_id',:t,true)",t=str(p.tenant_id))
            execute(c,"SELECT pg_advisory_xact_lock(hashtextextended(:t,1))",t=str(p.tenant_id))
            if not execute(c,"SELECT 1 FROM tenant").scalar_one_or_none():raise not_found()
            yield c
    finally:e.dispose()

def approve(c,p,cfg,body):
    if cfg.environment!="development" or not cfg.preview_evidence_directory:
        raise Problem(503,"bundle_store_unavailable","Qualified release store is not configured.")
    m=body["manifest"];key=body["bundle_digest"];root=cfg.preview_evidence_directory
    try:
        if digest(m)!=key:raise ValueError()
        sig=read_object(root,body["signature_ref"])
        pub=cfg.release_signing_keys[sig["key_id"]]
        if sig["manifest"]!=key:raise ValueError()
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub)).verify(bytes.fromhex(sig["signature"]),rfc8785.dumps(m))
        score=read_object(root,m["evaluation_scorecard_digest"])
        families=score["families"]
        if set(families)!=set(m["operation_families"]):
            raise ValueError()
        for k in ("engine_artifact_digest","feature_schema_digest","tool_digest"):
            read_blob(root,m[k],max_bytes=64*1024*1024)
        if m["purpose"]=="ranker":
            model=read_object(root,m["weights_digest"])
            if (score.get("gate")!="independent_verification_and_staging_pending"
                or any(v.get("decision")!="shadow" for v in families.values())
                or set(model["families"])!=set(families)
                or {v["operation_family"]:v["minimum_confidence"] for v in m["calibration"]}
                   != {kind:params["threshold"] for kind,params in model["families"].items()}):
                raise ValueError()
        elif score["environment"]!="synthetic-local" or any(v!={"passed":True,"unsafe":0} for v in families.values()):
            raise ValueError()
        store(root,m,"model-bundle")
    except Exception:raise Problem(422,"bundle_verification_failed","Signature, trusted key, manifest or operation-family scorecard failed verification.") from None
    row=execute(c,f"""INSERT INTO bundle_approval(tenant_id,purpose,bundle_digest,signature_ref,evaluation_ref,manifest_ref,operation_families)
      VALUES (:t,:purpose,CAST(:key AS graft.sha256_digest),:sig,:score,CAST(:key AS text),:families) ON CONFLICT DO NOTHING RETURNING {FIELDS}""",t=p.tenant_id,purpose=m["purpose"],key=key,sig=body["signature_ref"],score=m["evaluation_scorecard_digest"],families=m["operation_families"]).mappings().one_or_none()
    if not row:raise Problem(409,"bundle_exists","Bundle identity already recorded; withdrawal is terminal.")
    audit(c,p,"bundle.approved",{"bundle":key,"purpose":m["purpose"],"reason":body["reason"]})
    return clean(row)

def withdraw(c,p,purpose,key,body):
    row=execute(c,f"UPDATE bundle_approval SET withdrawn_at=now() WHERE purpose=:purpose AND bundle_digest=:key AND withdrawn_at IS NULL RETURNING {FIELDS}",purpose=purpose,key=key).mappings().one_or_none()
    if not row:raise not_found()
    audit(c,p,"bundle.withdrawn",{"bundle":key,"purpose":purpose,"reason":body["reason"]})
    return clean(row)
