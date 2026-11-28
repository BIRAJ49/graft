"""Local synthetic preview consumer. Separate worker login; no production source execution."""

import argparse
import json
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import create_engine

from domain.commands import digest
from services.api.config import ROOT, postgres_url
from services.api.database import execute, json_value
from services.api.directory import worker_directory
from services.api.fixtures import PRIMARY_TENANT
from services.worker.approval import bundle
from services.worker.fixtures import SEED_PATHS
from services.worker.pins import load_lock
from services.worker.replay import read_object, replay, store, validate_manifest


@contextmanager
def transaction(engine):
    with worker_directory().guard(PRIMARY_TENANT), engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL ROLE graft_worker")
        conn.exec_driver_sql("SET LOCAL search_path TO graft, pg_catalog, pg_temp")
        execute(
            conn,
            "SELECT set_config('graft.tenant_id',:tenant,true)",
            tenant=str(PRIMARY_TENANT),
        )
        yield conn


def snapshot(engine, campaign_id):
    """Atomically claim one revision-pinned job; expired leases can be recovered."""
    with transaction(engine) as conn:
        campaign = (
            execute(
                conn,
                "SELECT * FROM campaign WHERE campaign_id=:id FOR UPDATE",
                id=campaign_id,
            )
            .mappings()
            .one_or_none()
        )
        if not campaign or campaign["state"] != "draft" or campaign["preview_digest"]:
            return None
        row = (
            execute(
                conn,
                """SELECT * FROM work_item WHERE kind='preview' AND job_class='interactive_preview'
            AND payload->>'campaign_id'=:cid AND payload->>'revision'=:rev
            AND ((state='queued' AND available_at<=now()) OR (state='leased' AND lease_until<=now()))
            ORDER BY available_at,job_id LIMIT 1 FOR UPDATE SKIP LOCKED""",
                cid=str(campaign_id),
                rev=str(campaign["revision"]),
            )
            .mappings()
            .one_or_none()
        )
        if not row:
            return None
        if row["tries"] >= 6:
            execute(
                conn,
                "UPDATE work_item SET state='dead',lease_token=NULL,lease_until=NULL,last_error_code='retry_exhausted' WHERE job_id=:id",
                id=row["job_id"],
            )
            return None
        token = uuid4()
        execute(
            conn,
            """UPDATE work_item SET state='leased',lease_token=:token,lease_until=now()+interval '2 minutes',
            tries=tries+1 WHERE job_id=:id""",
            token=token,
            id=row["job_id"],
        )
        targets = (
            execute(
                conn,
                "SELECT * FROM target WHERE campaign_id=:id ORDER BY repo_id",
                id=campaign_id,
            )
            .mappings()
            .all()
        )
        target_list = []
        for target in targets:
            t = dict(target)
            t["workloads"] = [
                dict(w)
                for w in execute(
                    conn,
                    """SELECT tw.workload_id,tw.frozen_module AS module,
                tw.frozen_profile AS profile_digest,w.service_name AS inventory_key,w.environment
                FROM target_workload tw JOIN workload w USING(tenant_id,repo_id,workload_id)
                WHERE tw.campaign_id=:id AND tw.repo_id=:repo ORDER BY tw.workload_id""",
                    id=campaign_id,
                    repo=t["repo_id"],
                ).mappings()
            ]
            for w in t["workloads"]:
                w["workload_id"] = str(w["workload_id"])
            t["unmapped_workloads"] = [
                dict(g)
                for g in execute(
                    conn,
                    """SELECT inventory_key,environment FROM campaign_inventory_gap
                WHERE campaign_id=:id AND repo_id=:repo ORDER BY inventory_key,environment""",
                    id=campaign_id,
                    repo=t["repo_id"],
                ).mappings()
            ]
            target_list.append(t)
        return {
            **dict(campaign),
            "job_id": row["job_id"],
            "payload": row["payload"],
            "lease_token": token,
        }, target_list


def release(engine, snap, code, retry=True):
    row = snap[0]
    with transaction(engine) as conn:
        execute(
            conn,
            """UPDATE work_item SET state=CASE WHEN :retry AND tries<6 THEN 'queued' ELSE 'dead' END,
            available_at=now()+make_interval(secs=>LEAST(300,2^tries)::int),lease_token=NULL,lease_until=NULL,
            last_error_code=:code WHERE job_id=:id AND state='leased' AND lease_token=:token""",
            retry=retry,
            code=code,
            id=row["job_id"],
            token=row["lease_token"],
        )


def renew(engine, snap):
    row = snap[0]
    with transaction(engine) as conn:
        return bool(
            execute(
                conn,
                """UPDATE work_item SET lease_until=now()+interval '2 minutes'
            WHERE job_id=:id AND state='leased' AND lease_token=:token AND lease_until>now()
            RETURNING 1""",
                id=row["job_id"],
                token=row["lease_token"],
            ).scalar_one_or_none()
        )


def validate_snapshot(snap, result, output):
    row, targets = snap
    if (
        row["seed_repo_id"],
        row["seed_pr_number"],
        row["library_coordinate"],
        row["target_version"],
        row["selected_engine_kind"],
    ) != (101, 7, "example:client", "4.2.1", "rule_baseline"):
        raise ValueError("Unsupported synthetic seed")
    selection = row["seed_selection"]
    if (
        set(selection["paths"]) != set(SEED_PATHS)
        or selection.get("hunks")
        or selection.get("requested_fix_criteria")
    ):
        raise ValueError("Unsupported fixture selection")
    if (
        result["environment"] != "synthetic-local"
        or result["policy"] != row["policy_digest"]
        or result["engine_bundle"] != row["selected_engine_bundle"]
    ):
        raise ValueError("Replay does not match queued policy or engine")
    if not targets or any(
        t["repo_id"] not in (102, 103, 104, 105)
        or t["branch"] != "main"
        or t["build_profile"] != result["profile"]
        for t in targets
    ):
        raise ValueError("Unsupported fixture target/profile")
    for item in result["targets"]:
        if read_object(output, item["evidence_digest"]) != {
            k: v for k, v in item.items() if k != "evidence_digest"
        }:
            raise ValueError("Evidence digest mismatch")
        idx = read_object(output, item["index"])
        validate_manifest(idx, "index-manifest")
        if (
            idx["source_sha"] != item["base_sha"]
            or idx["build_profile"] != result["profile"]
        ):
            raise ValueError("Index binding mismatch")
        for build in item["builds"].values():
            v = read_object(output, build["verification"])
            d = read_object(output, build["dependency_manifest"])
            validate_manifest(v, "validation-manifest")
            validate_manifest(d, "resolved-dependencies")
            if (
                v["base_sha"] != item["base_sha"]
                or v["tested_tree_sha"] != d["build_tree_sha"]
                or v["dependency_manifest"] != build["dependency_manifest"]
                or v["build_profile"] != result["profile"]
                or v["policy_digest"] != result["policy"]
            ):
                raise ValueError("Verification binding mismatch")
            if d["input_kind"] == "candidate" and d["edit_plan"] != v["edit_plan"]:
                raise ValueError("Candidate plan mismatch")
    seed = read_object(output, result["seed"])
    if seed["before"] != result["seed_before"] or seed["after"] != result["seed_after"]:
        raise ValueError("Seed binding mismatch")


def decision_evidence(item):
    reason = item["reason"]
    sites = []
    if reason:
        for site in item["sites"] or [{}]:
            sites.append(
                dict(
                    module="billing",
                    reason=reason,
                    evidence_digest=item["evidence_digest"],
                    **{k: site[k] for k in ("path", "symbol") if k in site},
                )
            )
    summary = {
        "applicable": "Base passed; dependency-only failed at compile; transferred edit passed.",
        "already_fixed": "Typed replacement call present; fixture tests passed.",
        "needs_review": "Synthetic replay abstained: " + str(reason),
    }[item["decision"]]
    evidence = dict(
        version=1,
        summary=summary,
        sites=sites,
        artifacts={"index": item["index"]} if "index" in item else {},
    )
    evidence["artifacts"]["replay_evidence"] = item["evidence_digest"]
    for k in ("edit_plan", "fixed_index"):
        if k in item:
            evidence["artifacts"][k] = item[k]
    for k, v in item["builds"].items():
        evidence["artifacts"][k + "_verification"] = v["verification"]
    if reason:
        evidence["artifacts"]["failure_report"] = item["evidence_digest"]
    return evidence


def publish(engine, snap, result, output):
    validate_snapshot(snap, result, output)
    row, targets = snap
    campaign_id = row["campaign_id"]
    criteria = json.loads(
        (ROOT / "docs/contracts/fixtures/manifests.json").read_text()
    )["fix-criteria"]["valid"]
    criteria.update(
        approved_maven_ranges=["[4.2.1]"],
        required_api_patterns=[
            dict(
                kind="method",
                declaring_type="example.auth.Client",
                member="scopedTo",
                parameter_types=["java.lang.String"],
            )
        ],
        forbidden_api_patterns=[
            dict(
                kind="method",
                declaring_type="example.auth.Client",
                member="forTenant",
                parameter_types=["java.lang.String"],
            )
        ],
    )
    criteria_digest = store(output, criteria, "fix-criteria")
    _, evaluator = bundle(result, output)
    by_repo = {t["repo_id"]: t for t in result["targets"]}
    manifest = dict(
        environment="synthetic-local",
        campaign_id=str(campaign_id),
        revision=row["revision"],
        input_digest=row["payload"]["input_digest"],
        seed=result["seed"],
        tool=result["tool"],
        criteria=criteria_digest,
        evaluator=evaluator,
        targets=[
            dict(
                repo_id=t["repo_id"],
                profile=t["build_profile"],
                evidence=by_repo[t["repo_id"]]["evidence_digest"],
            )
            for t in targets
        ],
    )
    scope = dict(
        version=1,
        campaign_id=str(campaign_id),
        seed_repo_id=row["seed_repo_id"],
        seed_pr_number=row["seed_pr_number"],
        seed_before=result["seed_before"],
        seed_after=result["seed_after"],
        seed_selection=store(output, row["seed_selection"], "seed-selection"),
        policy_digest=row["policy_digest"],
        fix_criteria_digest=criteria_digest,
        evaluator_bundle=evaluator,
        library_coordinate=row["library_coordinate"],
        target_version=row["target_version"],
        engine_kind=row["selected_engine_kind"],
        engine_bundle=row["selected_engine_bundle"],
        targets=[
            {
                k: t[k]
                for k in (
                    "repo_id",
                    "branch",
                    "build_profile",
                    "required_checks",
                    "workloads",
                    "unmapped_workloads",
                )
            }
            for t in targets
        ],
    )
    if row["predecessor_id"]:
        scope["predecessor_id"] = str(row["predecessor_id"])
    if row["selected_shadow_ranker_bundle"]:
        scope["shadow_ranker_bundle"] = row["selected_shadow_ranker_bundle"]
    manifest["scope"] = store(output, scope, "scope-manifest")
    manifest["target_revisions"] = [
        dict(
            repo_id=t["repo_id"],
            sha=by_repo[t["repo_id"]]["base_sha"],
            modules=by_repo[t["repo_id"]]["modules"],
        )
        for t in targets
    ]
    if row.get("source_pins"): manifest["provider_sources"]={str(k):v for k,v in row["source_pins"].items()}
    preview = store(output, manifest)
    evidence_by_repo = {}
    for target in targets:
        repo = target["repo_id"]
        evidence = decision_evidence(by_repo[repo])
        store(output, evidence, "target-decision-evidence")
        evidence_by_repo[repo] = evidence
    with transaction(engine) as conn:
        # Lock campaign before the job, matching draft edits. No network or builds in transaction.
        current = (
            execute(
                conn,
                "SELECT revision,state,preview_digest FROM campaign WHERE campaign_id=:id FOR UPDATE",
                id=campaign_id,
            )
            .mappings()
            .one_or_none()
        )
        if (
            not current
            or current["revision"] != row["revision"]
            or current["state"] != "draft"
            or current["preview_digest"]
        ):
            execute(
                conn,
                "UPDATE work_item SET state='canceled',lease_token=NULL,lease_until=NULL WHERE job_id=:id AND state='leased' AND lease_token=:token",
                id=row["job_id"],
                token=row["lease_token"],
            )
            return False
        job = (
            execute(
                conn,
                "SELECT state,payload,lease_token FROM work_item WHERE job_id=:id FOR UPDATE",
                id=row["job_id"],
            )
            .mappings()
            .one_or_none()
        )
        if (
            not job
            or job["state"] != "leased"
            or job["payload"] != row["payload"]
            or job["lease_token"] != row["lease_token"]
        ):
            return False
        if not execute(
            conn,
            "SELECT lock_preview_approval('rule_baseline',:key)",
            key=result["engine_bundle"],
        ).scalar_one():
            raise RuntimeError("Baseline approval unavailable")
        if not execute(
            conn, "SELECT lock_preview_approval('evaluator',:key)", key=evaluator
        ).scalar_one():
            raise RuntimeError(
                "Synthetic evaluator must be explicitly approved before publishing"
            )
        if not execute(
            conn,
            "SELECT lease_until>clock_timestamp() FROM work_item WHERE job_id=:id",
            id=row["job_id"],
        ).scalar_one():
            return False
        source_authorization(conn,snap)
        for t in targets:
            item = by_repo[t["repo_id"]]
            execute(
                conn,
                """UPDATE target SET decision=:decision,indexed_sha=:sha,index_manifest=:idx,
                decision_evidence=CAST(:evidence AS jsonb) WHERE campaign_id=:id AND repo_id=:repo""",
                decision=item["decision"],
                sha=item["base_sha"],
                idx=item.get("index"),
                evidence=json_value(evidence_by_repo[t["repo_id"]]),
                id=campaign_id,
                repo=t["repo_id"],
            )
        counts = (
            execute(
                conn,
                """SELECT count(*) AS repositories,
            (SELECT count(*) FROM target_workload WHERE campaign_id=:id) AS workloads,
            count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM target_workload w
                WHERE w.campaign_id=t.campaign_id AND w.repo_id=t.repo_id) AND NOT EXISTS (SELECT 1 FROM campaign_inventory_gap g WHERE g.campaign_id=t.campaign_id AND g.repo_id=t.repo_id)) AS unmapped_repositories
            FROM target t WHERE campaign_id=:id""",
                id=campaign_id,
            )
            .mappings()
            .one()
        )
        summary = {**counts, "estimated_sandbox_minutes": 0}
        execute(
            conn,
            """UPDATE campaign SET seed_before=:before,seed_after=:after,
            preview_digest=:preview,preview_manifest_ref=:ref,preview_evaluator_bundle=:tool,
            preview_summary=CAST(:summary AS jsonb),fix_criteria=CAST(:criteria AS jsonb),
            fix_criteria_digest=:criteria_digest,revision=revision+1
            WHERE campaign_id=:id AND revision=:rev AND state='draft'""",
            before=result["seed_before"],
            after=result["seed_after"],
            preview=preview,
            ref=preview,
            tool=evaluator,
            summary=json_value(summary),
            criteria=json_value(criteria),
            criteria_digest=criteria_digest,
            id=campaign_id,
            rev=row["revision"],
        )
        execute(
            conn,
            "UPDATE work_item SET state='done',lease_token=NULL,lease_until=NULL,last_error_code=NULL WHERE job_id=:id",
            id=row["job_id"],
        )
        return True


def source_authorization(conn,snap):
    row,targets=snap
    requester=row["payload"].get("requester")
    if not requester: raise ValueError("Preview needs a fresh authorized draft revision")
    role=execute(conn,"SELECT role FROM membership WHERE issuer=:issuer AND subject=:subject",**requester).scalar_one_or_none()
    if role not in ("campaign_owner","admin"): raise ValueError("Preview requester is no longer authorized")
    ids=[row["seed_repo_id"]]+[t["repo_id"] for t in targets]
    records=execute(conn,"""SELECT r.*,i.enabled AND r.enabled AS available,g.level
        FROM repository r JOIN installation i USING(tenant_id,installation_id)
        JOIN repo_grant g USING(tenant_id,repo_id)
        WHERE r.repo_id=ANY(CAST(:ids AS bigint[])) AND g.issuer=:issuer AND g.subject=:subject""",ids=ids,**requester).mappings().all()
    by_repo={r["repo_id"]:dict(r) for r in records}
    if any(i not in by_repo or not by_repo[i]["available"] or by_repo[i]["installation_id"]!=101 or (i!=row["seed_repo_id"] and by_repo[i]["level"]!="manage") for i in ids):
        raise ValueError("Source access was revoked or source is outside the recorded provider")
    return by_repo


def pin_recorded_sources(engine,snap,output):
    from adapters.github import seed,snapshot
    from types import SimpleNamespace
    from domain.artifacts import store_blob
    with transaction(engine) as conn:
        repos=source_authorization(conn,snap)
    row,targets=snap
    config=SimpleNamespace(environment="development",github_mode="recorded")
    candidate=seed(config,repos[row["seed_repo_id"]],row["seed_pr_number"])
    pins={}
    for i,refs in [(row["seed_repo_id"],[candidate["seed_before"],candidate["seed_after"]])]+[(t["repo_id"],[t["branch"]]) for t in targets]:
        pins[i]=[]
        for ref in refs:
            item=snapshot(config,repos[i],ref)
            if store_blob(output,item["archive"])!=item["archive_digest"]: raise ValueError("Source archive digest mismatch")
            pins[i].append({"sha":item["sha"],"archive_digest":item["archive_digest"]})
    return pins


def process(engine, snap, output, maven, java):
    import threading

    stop = threading.Event()
    lost = threading.Event()

    def heartbeat():
        while not stop.wait(30):
            try:
                if not renew(engine, snap):
                    lost.set()
                    return
            except Exception:
                lost.set()
                return

    row, targets = snap
    lock = load_lock(output, maven, java)
    if any(t["build_profile"] != digest(lock["profile"]) for t in targets):
        raise ValueError("Draft profile differs from enrolled toolchain")
    pins=pin_recorded_sources(engine,snap,output)
    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        result = replay(
            output,
            maven,
            java,
            tenant_policy=row["policy_snapshot"],
            engine_bundle=row["selected_engine_bundle"],
        )
        if [result["seed_before"],result["seed_after"]]!=[p["sha"] for p in pins[row["seed_repo_id"]]] or any(t["base_sha"]!=pins[t["repo_id"]][0]["sha"] for t in result["targets"] if t["repo_id"] in pins):
            raise ValueError("Replay differs from provider-pinned source")
        row["source_pins"]=pins
        if lost.is_set():
            return False
        return publish(engine, snap, result, output)
    finally:
        stop.set()
        thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=UUID, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--maven", required=True)
    parser.add_argument("--java", required=True)
    args = parser.parse_args()
    if os.environ.get("GRAFT_ENVIRONMENT") != "development":
        parser.error("Synthetic preview is development-only")
    engine = create_engine(postgres_url(os.environ["GRAFT_WORKER_DATABASE_URL"]))
    try:
        snap = snapshot(engine, args.campaign)
        if not snap:
            parser.error("No current queued preview")
        try:
            result = process(engine, snap, args.output.resolve(), args.maven, args.java)
            print(json.dumps({"published": result, "campaign_id": str(args.campaign)}))
        except ValueError:
            release(engine, snap, "unsupported_inputs", retry=False)
            raise
        except Exception:
            release(engine, snap, "replay_failed")
            raise
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
