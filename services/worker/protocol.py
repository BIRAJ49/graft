"""Versioned worker messages. The local fixture is not a qualified VM."""
import json
from datetime import UTC,datetime
from functools import cache
from jsonschema import Draft202012Validator,FormatChecker
from domain.commands import digest
from domain.artifacts import read_blob
from services.api.config import ROOT
from services.worker.replay import read_object,store,validate_manifest
from services.worker.staging import assess,fixture_image,statement,sign_statement,verify_statement
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

@cache
def validator():
    return Draft202012Validator(json.loads((ROOT/"docs/contracts/work-message.schema.json").read_text()),format_checker=FormatChecker())

def validate(message):
    validator().validate(message)
    return message

def admission(environment,backend):
    if environment!="development" or backend!="fixture-native":
        raise ValueError("No qualified VM backend is configured; fixture execution denied")

def request(job,inputs,stage,stage_input,attempt=None,base=None):
    payload={"deadline":job["deadline_at"].astimezone(UTC).isoformat(),"scope_digest":inputs["scope_digest"],"policy_digest":inputs["policy_digest"],"tool_digest":inputs["tool_digest"],"stage_input":stage_input}
    return validate(dict(schema_version=1,message_type="request",tenant_id=inputs["tenant_id"],campaign_id=inputs["campaign_id"],
      repo_id=inputs["repo_id"],attempt=inputs["attempt"] if attempt is None else attempt,job_id=str(job["job_id"]),
      lease_token=str(job["lease_token"]),stage=stage,base_sha=base or inputs["base_sha"],input_digest=digest(payload),payload=payload))

def result(req,key=None,reason=None,report=None):
    out={**req,"message_type":"failure" if reason else "result","payload":{"reason":reason,"report_digest":report} if reason else {"output_manifest":key,"completed_at":datetime.now(UTC).isoformat()}}
    return validate(out)

def consume(req,res,root):
    validate(req);validate(res)
    if req["message_type"]!="request" or res["message_type"] not in ("result","failure") or any(req[k]!=res[k] for k in req if k not in ("message_type","payload")) or req["input_digest"]!=digest(req["payload"]):
        raise ValueError("Worker result binding mismatch")
    if datetime.fromisoformat(req["payload"]["deadline"])<=datetime.now(UTC):
        raise ValueError("Worker deadline expired")
    key=res["payload"].get("output_manifest") or res["payload"]["report_digest"]
    out=read_object(root,key)
    if res["message_type"]=="failure":return out
    stage=req["stage"]; inp=req["payload"]["stage_input"]
    if stage=="index":
        validate_manifest(out,"index-manifest")
        if out["source_sha"]!=req["base_sha"] or out["build_profile"]!=inp["resolver_profile"]:raise ValueError("Index binding mismatch")
    elif stage=="rank":
        validate_manifest(out,"edit-plan")
        if any(out[k]!=inp[k] for k in ("seed_index","target_index","engine_bundle","engine_kind")) or out["base_sha"]!=req["base_sha"] or out["policy_digest"]!=req["payload"]["policy_digest"] or out["tool_digest"]!=req["payload"]["tool_digest"]:raise ValueError("Plan binding mismatch")
    elif stage=="verify":
        validate_manifest(out,"validation-manifest")
        deps=read_object(root,inp["dependency_manifest"]);validate_manifest(deps,"resolved-dependencies")
        if out["base_sha"]!=req["base_sha"] or out["tested_tree_sha"]!=inp["build_tree_sha"] or out["dependency_manifest"]!=inp["dependency_manifest"] or out["build_profile"]!=inp["build_profile"] or out["build_mode"]!=inp["mode"] or out["tool_digest"]!=req["payload"]["tool_digest"] or out["policy_digest"]!=req["payload"]["policy_digest"] or deps["source_sha"]!=req["base_sha"] or deps["build_tree_sha"]!=inp["build_tree_sha"] or deps["build_profile"]!=inp["build_profile"]:
            raise ValueError("Verification binding mismatch")
        if inp["mode"]=="candidate" and (out.get("edit_plan")!=inp["edit_plan"] or deps.get("edit_plan")!=inp["edit_plan"] or deps["input_kind"]!="candidate"):
            raise ValueError("Candidate cache binding mismatch")
    elif stage=="assess":
        validate_manifest(out,"assessment-manifest")
        if out["campaign_id"]!=req["campaign_id"] or out["repo_id"]!=req["repo_id"] or req["base_sha"]!=inp["built_sha"] or any(out[k]!=inp[k] for k in inp if k!="source_archive"):
            raise ValueError("Assessment binding mismatch")
    return out

def execute_fixture(root,job,inputs,replay):
    """Convert actual offline replay outputs into checked protocol stages."""
    from services.worker.fixtures import SEED_PATHS
    item=next(t for t in replay["targets"] if t["repo_id"]==inputs["repo_id"])
    if item["evidence_digest"]!=inputs["evidence"] or item["base_sha"]!=inputs["base_sha"] or replay["tool"]!=inputs["tool_digest"] or replay["policy"]!=inputs["policy_digest"] or replay["engine_bundle"]!=inputs["engine_bundle"]:
        raise ValueError("Replay no longer matches sealed input")
    seed=read_object(root,inputs["seed"])
    source=inputs["source"][0]["archive_digest"]
    read_blob(root,source,max_bytes=64*1024*1024)
    artifacts={"seed_index":seed["after_index"],"target_index":item["index"]}
    messages=[]
    def stage(name,inp,key=None,reason=None,report=None,attempt=None,base=None):
        req=request(job,inputs,name,inp,attempt,base)
        res=result(req,key,reason,report)
        value=consume(req,res,root)
        messages.append({"request":req,"response":res})
        return value
    if item["decision"]!="applicable":
        reason=item["reason"] or "unsupported_operation"
        report=store(root,{"reason":reason,"sites":item["sites"],"scope_complete":False})
        # Unsupported targets abstain at the rank boundary rather than inventing an index cache.
        stage("rank",{"seed_index":seed["after_index"],"target_index":item["index"],"engine_kind":inputs["engine_kind"],"engine_bundle":inputs["engine_bundle"]},reason=reason,report=report)
        artifacts["failure_report"]=report
        return {"state":"needs_review","reason":reason,"scope_complete":False,"artifacts":artifacts,"messages":messages}
    base=item["builds"]["base"]; candidate=item["builds"]["transferred"]
    stage("index",{"source_archive":source,"resolver_profile":inputs["profile"],"dependency_manifest":base["dependency_manifest"]},item["index"])
    plan=stage("rank",{"seed_index":seed["after_index"],"target_index":item["index"],"engine_kind":inputs["engine_kind"],"engine_bundle":inputs["engine_bundle"]},item["edit_plan"])
    allowed=set(SEED_PATHS)
    paths={op.get("path") or op.get("site",{}).get("path") for op in plan["operations"]}
    if not paths or not paths<=allowed or any(op["kind"] not in ("replace_method","update_maven_property") for op in plan["operations"]) or plan["abstentions"]:
        raise ValueError("Plan outside approved fixture scope")
    for label,build,mode in [("base_comparison",base,"base_comparison"),("validation",candidate,"candidate")]:
        inp={"source_archive":source,"build_profile":inputs["profile"],"mode":mode,"dependency_manifest":build["dependency_manifest"],"build_tree_sha":build["tree"]}
        if mode=="candidate":inp["edit_plan"]=item["edit_plan"]
        val=stage("verify",inp,build["verification"])
        artifacts[label]=build["verification"]
    artifacts["plan"]=item["edit_plan"];artifacts["diff"]=store(root,{"diff":item["diff"]})
    if not val["scope_complete"] or any(x["result"]!="passed" for x in val["checks"]):
        artifacts["failure_report"]=store(root,{"reason":"build_failed","scope_complete":False,"checks":val["checks"]})
        return {"state":"failed","reason":"build_failed","scope_complete":False,"artifacts":artifacts,"messages":messages}
    # Local signed fixture attestation; never insert into production coverage tables.
    fixed=read_object(root,item["fixed_index"]);built=fixed["source_sha"]
    subject=fixture_image(root,candidate);stmt,_=statement(root,subject,built,candidate,inputs["profile"])
    signer=Ed25519PrivateKey.generate();receipt=sign_statement(root,stmt,signer)
    proof=verify_statement(root,receipt,signer.public_key())
    outcome=assess(root,subject,receipt,signer.public_key(),candidate,built,inputs["profile"],True)
    attestation=store(root,{"environment":"synthetic-local","receipt":receipt,"public_key":signer.public_key().public_bytes_raw().hex(),"statement":proof})
    # Candidate source archive is separately reconstructed from the known reviewed fixture and checked against the built commit.
    from tempfile import TemporaryDirectory
    from pathlib import Path
    import subprocess
    from services.worker.fixtures import generate,git
    from domain.artifacts import store_blob
    with TemporaryDirectory() as tmp:
        p,_,_=generate(Path(tmp))[inputs["repo_id"]]
        subprocess.run(["git","-C",str(p),"apply","--index","-"],input=(item["diff"]+"\n").encode(),check=True,capture_output=True)
        if git(p,"write-tree")!=candidate["tree"]:raise ValueError("Candidate tree mismatch")
        git(p,"commit","-qm","Deterministic candidate")
        if git(p,"rev-parse","HEAD")!=built:raise ValueError("Candidate commit mismatch")
        archive=subprocess.run(["git","-C",str(p),"archive","--format=tar",built],check=True,capture_output=True).stdout
        candidate_source=store_blob(root,archive)
    inp={"source_archive":candidate_source,"built_sha":built,"artifact_digest":subject,"attestation_ref":attestation,"build_profile":inputs["profile"],"module":"billing","evaluator_bundle":inputs["evaluator_bundle"],"fix_criteria_digest":inputs["criteria"],"dependency_manifest":candidate["dependency_manifest"],"packaged_output_digest":candidate["packaged_output"]}
    report=store(root,{"environment":"synthetic-local","result":outcome,"fixed_index":item["fixed_index"]})
    assessment=store(root,{"version":1,"campaign_id":inputs["campaign_id"],"repo_id":inputs["repo_id"],**{k:v for k,v in inp.items() if k!="source_archive"},"result":outcome,"report_digest":report},"assessment-manifest")
    stage("assess",inp,assessment,attempt=0,base=built)
    return {"state":"ready","scope_complete":True,"artifacts":artifacts,"messages":messages,"assessment":assessment}
