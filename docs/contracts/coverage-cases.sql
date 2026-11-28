-- Run in a disposable database after schema.sql and production.sql, as the
-- migration owner with CREATEROLE. The fixture and its runtime role roll back.
BEGIN;
SET LOCAL search_path TO graft, public;
CREATE ROLE graft_architecture_reader;
GRANT USAGE ON SCHEMA graft TO graft_architecture_reader;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA graft TO graft_architecture_reader;
GRANT DELETE ON fixed_milestone,deployment_observation TO graft_architecture_reader;
GRANT EXECUTE ON FUNCTION project_workload_evidence(uuid,bigint,uuid),read_campaign_summaries(text,text)
    TO graft_architecture_reader;
SET LOCAL ROLE graft_architecture_reader;
SELECT set_config('graft.tenant_id','00000000-0000-4000-8000-000000000001',true);

DO $cases$
DECLARE
    t uuid := current_setting('graft.tenant_id')::uuid;
    c uuid := gen_random_uuid();
    canceled uuid := gen_random_uuid();
    w uuid := gen_random_uuid();
    late uuid := gen_random_uuid();
    sibling uuid := gen_random_uuid();
    builder uuid := gen_random_uuid();
    clean_builder uuid := gen_random_uuid();
    pr uuid := gen_random_uuid();
    abandoned uuid := gen_random_uuid();
    ev graft.sha256_digest := 'sha256:'||repeat('e',64);
    fixed graft.sha256_digest := 'sha256:'||repeat('a',64);
    unpatched graft.sha256_digest := 'sha256:'||repeat('b',64);
    delayed graft.sha256_digest := 'sha256:'||repeat('f',64);
    unaffected graft.sha256_digest := 'sha256:'||repeat('9',64);
    source graft.git_sha := repeat('c',40);
    edited graft.git_sha := repeat('d',40);
    fixed_time timestamptz := now()-interval '2 minutes';
    old_fixed_time timestamptz := now()-interval '1 hour';
    exemption uuid := gen_random_uuid();
    actual text;
    summary jsonb;
    snapshot uuid := gen_random_uuid();
    payload jsonb;
    bad_payload jsonb;
    canonical bytea;
    bad_canonical bytea;
BEGIN
    INSERT INTO tenant (tenant_id,name,policy_digest) VALUES (t,'fixture',ev);
    INSERT INTO work_item (tenant_id,job_id,operation_key,kind,job_class,payload,state)
    VALUES (t,gen_random_uuid(),'verify','verify','bulk_verify','{}','queued'),
           (t,gen_random_uuid(),'evidence','project','evidence','{}','queued'),
           (t,gen_random_uuid(),'publish','publish','publication','{}','queued');
    INSERT INTO installation (tenant_id,installation_id,account_id) VALUES (t,101,11);
    INSERT INTO repository (tenant_id,repo_id,installation_id,full_name,owner_team)
        VALUES (t,10,101,'example/orders','orders'),(t,11,101,'example/billing','platform'),
            (t,12,101,'example/private','platform');
    INSERT INTO membership VALUES (t,'https://id.example','orders-maintainer','maintainer');
    INSERT INTO repo_grant VALUES (t,'https://id.example','orders-maintainer',10,'review');
    INSERT INTO bundle_approval (tenant_id,purpose,bundle_digest,signature_ref,evaluation_ref,manifest_ref,operation_families)
        VALUES (t,'evaluator',ev,'signed-test','test-evaluation','evaluator',ARRAY['rename']),
            (t,'rule_baseline',ev,'signed-rule','rule-evaluation','rules',ARRAY['rename']),
            (t,'evaluator',unpatched,'other-evaluator','other-evaluation','other',ARRAY['rename']);
    INSERT INTO package_policy (tenant_id,policy_digest,manifest_ref) VALUES (t,ev,'package-policy');
    INSERT INTO build_profile VALUES (t,10,ev,'maven-profile',ev),(t,12,ev,'hidden-profile',ev);
    IF canonical_active_set_digest(ARRAY[unpatched,fixed]) <>
        'sha256:b7cc444b1f09d1e380d2a82f6ae10447932ce3b91f31b0ab2e659f7a7fdea15f'
        THEN RAISE EXCEPTION 'Canonical active set test vector diverged'; END IF;
    INSERT INTO build_profile_module VALUES (t,10,ev,'billing'),(t,10,ev,'ledger');
    UPDATE repository SET default_build_profile=ev WHERE tenant_id=t AND repo_id=10;
    BEGIN
        UPDATE repository SET default_build_profile=unpatched WHERE tenant_id=t AND repo_id=10;
        RAISE EXCEPTION 'A repository default accepted an unregistered profile';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    INSERT INTO workload (tenant_id,workload_id,repo_id,service_name,environment,reporter_identity,
        reporter_issuer,max_evidence_age,build_module,build_profile_digest)
    VALUES (t,w,10,'billing','production','cd-billing','https://issuer.example','10 minutes','billing',ev),
        (t,late,10,'billing','staging','cd-staging','https://issuer.example','10 minutes','billing',ev),
        (t,sibling,10,'ledger','production','cd-ledger','https://issuer.example','10 minutes','ledger',ev);

    -- Create from a PR reference and policy only, while GitHub is offline.
    INSERT INTO campaign (tenant_id,campaign_id,seed_repo_id,seed_pr_number,seed_selection,
        library_coordinate,target_version,policy_snapshot,policy_digest,selected_engine_kind,selected_engine_bundle,state,created_by)
    VALUES (t,c,11,1,'{"version":1,"paths":["private/pom.xml"]}','example:client','3','{}',ev,'rule_baseline',ev,'draft','owner');
    IF EXISTS (SELECT 1 FROM campaign WHERE campaign_id=c AND (preview_ready OR seed_before IS NOT NULL))
        THEN RAISE EXCEPTION 'Draft uses invented seed evidence'; END IF;
    INSERT INTO campaign (tenant_id,campaign_id,seed_repo_id,seed_pr_number,seed_selection,
        library_coordinate,target_version,policy_snapshot,policy_digest,selected_engine_kind,selected_engine_bundle,state,created_by)
    VALUES (t,canceled,11,2,'{"version":1,"paths":["pom.xml"]}','example:client','3','{}',ev,'rule_baseline',ev,'draft','owner');
    UPDATE campaign SET seed_selection='{"version":1,"paths":["client/pom.xml"]}',revision=revision+1
        WHERE campaign_id=canceled;
    UPDATE campaign SET state='canceled' WHERE campaign_id=canceled;
    IF NOT EXISTS (SELECT 1 FROM campaign WHERE campaign_id=canceled AND state='canceled'
        AND seed_before IS NULL AND seed_selection->'paths'->>0='client/pom.xml')
        THEN RAISE EXCEPTION 'Unresolved draft could not be edited and canceled'; END IF;
    BEGIN
        UPDATE campaign SET state='draft' WHERE campaign_id=canceled;
        RAISE EXCEPTION 'Reactivated an unresolved canceled draft';
    EXCEPTION WHEN check_violation THEN NULL; END;
    INSERT INTO target (tenant_id,campaign_id,repo_id,branch,build_profile,required_checks)
        VALUES (t,c,10,'main',ev,'[]'),(t,c,12,'main',ev,'[]');
    INSERT INTO campaign_inventory_gap VALUES (t,c,10,'orders-secondary','production');
    INSERT INTO target_workload VALUES (t,c,10,w,'billing',ev),(t,c,10,late,'billing',ev),(t,c,10,sibling,'ledger',ev);
    IF (SELECT count(*) FROM current_workload_evidence WHERE campaign_id=c AND status='unknown'
        AND generation IS NULL AND active_artifact_digests IS NULL)<>3
        THEN RAISE EXCEPTION 'Draft rollout omitted registered workloads or leaked live evidence'; END IF;
    BEGIN
        INSERT INTO campaign_scope (tenant_id,campaign_id,scope_digest,manifest_ref,evaluator_bundle,fix_criteria,fix_criteria_digest,engine_kind,engine_bundle)
            VALUES (t,c,ev,'frozen-scope',ev,'{}',ev,'rule_baseline',ev);
        RAISE EXCEPTION 'Sealed a draft before resolving its seed';
    EXCEPTION WHEN check_violation THEN NULL; END;
    UPDATE campaign SET seed_before=source,seed_after=edited,preview_digest=ev,preview_summary='{}',
        preview_manifest_ref='frozen-scope',preview_evaluator_bundle=ev,
        fix_criteria='{}',fix_criteria_digest=ev WHERE campaign_id=c;
    BEGIN
        INSERT INTO campaign_scope (tenant_id,campaign_id,scope_digest,manifest_ref,evaluator_bundle,fix_criteria,fix_criteria_digest,engine_kind,engine_bundle)
            VALUES (t,c,ev,'frozen-scope',unpatched,'{}',ev,'rule_baseline',ev);
        RAISE EXCEPTION 'Preview sealed with a different approved evaluator';
    EXCEPTION WHEN check_violation THEN NULL; END;
    INSERT INTO campaign_scope (tenant_id,campaign_id,scope_digest,manifest_ref,evaluator_bundle,fix_criteria,fix_criteria_digest,engine_kind,engine_bundle)
        VALUES (t,c,ev,'frozen-scope',ev,'{}',ev,'rule_baseline',ev);
    UPDATE campaign SET state='active' WHERE campaign_id=c;
    SELECT to_jsonb(v) INTO STRICT summary
    FROM read_campaign_summaries('https://id.example','orders-maintainer') v WHERE campaign_id=c;
    IF summary ?| ARRAY['seed_repo_id','seed_pr_number','selected_paths','policy_digest']
        OR (summary->>'repositories')::int<>1 OR (summary->>'workloads')::int<>3
        OR (summary->>'unmapped_workloads')::int<>1 OR (summary->>'unmapped_repositories')::int<>0
        OR EXISTS (SELECT 1 FROM read_campaign_summaries('https://id.example','outsider'))
    THEN RAISE EXCEPTION 'Summary exposed hidden campaign details or totals'; END IF;
    payload := jsonb_build_object('snapshot_id',snapshot,'campaign_id',c,'campaign_revision',1,
        'coverage_basis','approved_campaign_scope',
        'workloads',jsonb_build_array(jsonb_build_object('workload_id',w,'repo_id',10,'status','unknown','disposition','in_scope')),
        'unmapped_repo_ids',jsonb_build_array(12),
        'unmapped_workloads',jsonb_build_array(jsonb_build_object('repo_id',10,'inventory_key','orders-secondary','environment','production')),
        'counts',jsonb_build_object('denominator',3,'fixed',0,'unaffected',0,'excluded',0,'unresolved',3));
    canonical := convert_to(payload::text,'UTF8');
    BEGIN
        INSERT INTO evidence_snapshot (tenant_id,campaign_id,snapshot_id,campaign_revision,payload,canonical_payload,payload_digest)
            VALUES (t,c,snapshot,1,payload,canonical,ev);
        RAISE EXCEPTION 'Accepted a mismatched canonical payload hash';
    EXCEPTION WHEN check_violation THEN NULL; END;
    bad_payload := jsonb_set(payload,'{counts,fixed}','1');
    bad_canonical := convert_to(bad_payload::text,'UTF8');
    BEGIN
        INSERT INTO evidence_snapshot (tenant_id,campaign_id,snapshot_id,campaign_revision,payload,canonical_payload,payload_digest)
            VALUES (t,c,snapshot,1,bad_payload,bad_canonical,'sha256:'||encode(sha256(bad_canonical),'hex'));
        RAISE EXCEPTION 'Accepted miscounted evidence with matching bytes and digest';
    EXCEPTION WHEN check_violation THEN NULL; END;
    INSERT INTO evidence_snapshot (tenant_id,campaign_id,snapshot_id,campaign_revision,payload,canonical_payload,payload_digest)
        VALUES (t,c,snapshot,1,payload,canonical,'sha256:'||encode(sha256(canonical),'hex'));
    BEGIN
        UPDATE target SET branch='other' WHERE campaign_id=c;
        RAISE EXCEPTION 'Changed a sealed target';
    EXCEPTION WHEN check_violation THEN NULL; END;
    UPDATE target SET decision='applicable' WHERE campaign_id=c;

    INSERT INTO bundle_approval (tenant_id,purpose,bundle_digest,signature_ref,evaluation_ref,manifest_ref,operation_families)
        VALUES (t,'ranker',ev,'shadow-model','ranker-evaluation','ranker',ARRAY['rename']);
    BEGIN
        INSERT INTO attempt (tenant_id,campaign_id,repo_id,attempt_no,base_sha,engine_kind,
            engine_bundle,policy_digest,tool_digest,input_manifest,state)
            VALUES (t,c,10,1,source,'ranker',ev,ev,ev,ev,'planned');
        RAISE EXCEPTION 'An approved ranker replaced the sealed pilot engine';
    EXCEPTION WHEN check_violation THEN NULL; END;
    INSERT INTO attempt (tenant_id,campaign_id,repo_id,attempt_no,base_sha,engine_kind,
        engine_bundle,policy_digest,tool_digest,input_manifest,edit_plan,validation_manifest,scope_complete,state)
        VALUES (t,c,10,1,source,'rule_baseline',ev,ev,ev,ev,ev,fixed,true,'ready');
    INSERT INTO attempt_artifact (tenant_id,campaign_id,repo_id,attempt_no,kind,digest,object_ref)
        VALUES (t,c,10,1,'base_comparison',ev,'baseline'),(t,c,10,1,'failure_report',unpatched,'diagnostics');
    INSERT INTO pull_request (tenant_id,pr_id,campaign_id,repo_id,attempt_no,publication_branch,
        state,published_sha) VALUES (t,abandoned,c,10,1,'graft/test','publishing',source);
    UPDATE pull_request SET state='abandoned' WHERE pr_id=abandoned;
    INSERT INTO pull_request (tenant_id,pr_id,campaign_id,repo_id,attempt_no,publication_branch,
        pr_number,state,published_sha,current_head_sha) VALUES (t,pr,c,10,1,'graft/test',21,'open',source,source);
    INSERT INTO pr_head_verification (tenant_id,pr_id,head_sha,checked_sha,check_context,validation_manifest,result)
        VALUES (t,pr,source,source,'head',fixed,'passed');
    UPDATE pull_request SET current_head_sha=edited WHERE pr_id=pr;
    INSERT INTO pr_head_verification (tenant_id,pr_id,head_sha,checked_sha,check_context,validation_manifest,result)
        VALUES (t,pr,edited,edited,'head',unpatched,'passed');
    BEGIN
        INSERT INTO review_decision (tenant_id,decision_id,campaign_id,repo_id,attempt_no,reviewer,outcome,reason,
            evidence,pr_id,expected_head_sha,verified_sha,verification_context,verification_manifest)
        VALUES (t,gen_random_uuid(),c,10,1,'orders-maintainer','accept','reviewed','{}',pr,source,source,'head',fixed);
        RAISE EXCEPTION 'Accepted a superseded review head';
    EXCEPTION WHEN check_violation THEN NULL; END;
    INSERT INTO review_decision (tenant_id,decision_id,campaign_id,repo_id,attempt_no,reviewer,outcome,reason,
        evidence,pr_id,expected_head_sha,verified_sha,verification_context,verification_manifest)
    VALUES (t,gen_random_uuid(),c,10,1,'orders-maintainer','accept','reviewed','{}',pr,edited,edited,'head',unpatched);
    IF (SELECT count(*) FROM pr_head_verification WHERE pr_id=pr)<>2
        OR NOT EXISTS (SELECT 1 FROM attempt WHERE campaign_id=c AND validation_manifest=fixed)
        THEN RAISE EXCEPTION 'Edited PR lost original attempt or head evidence'; END IF;
    BEGIN
        UPDATE attempt SET validation_manifest=unpatched WHERE campaign_id=c;
        RAISE EXCEPTION 'Overwrote original verification';
    EXCEPTION WHEN check_violation THEN NULL; END;

    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=w;
    IF actual<>'unknown' THEN RAISE EXCEPTION 'No observations: %',actual; END IF;
    BEGIN
        INSERT INTO deployment_observation VALUES (t,w,1,9,now(),now(),ARRAY[fixed],ev,ev,'bad-active-set');
        RAISE EXCEPTION 'Observation accepted an invalid active set digest';
    EXCEPTION WHEN check_violation THEN NULL; END;
    INSERT INTO deployment_observation VALUES (t,w,1,10,now(),now(),ARRAY[fixed,unpatched],canonical_active_set_digest(ARRAY[fixed,unpatched]),ev,'canary');
    INSERT INTO trusted_builder VALUES(t,10,builder,'ci-issuer','ci-subject',ev,NULL),
        (t,10,clean_builder,'ci-issuer','clean-subject',ev,NULL);
    INSERT INTO build_attestation VALUES(t,10,'fixed-proof',builder,fixed,source,ev,'billing',ev,ev,ev,now());
    INSERT INTO artifact_assessment (tenant_id,campaign_id,repo_id,artifact_digest,build_profile,module_name,
        assessment_id,built_sha,evaluator_bundle,fix_criteria_digest,result,provenance_ref,packaged_output_digest,dependency_manifest,evidence_ref)
    VALUES (t,c,10,fixed,ev,'billing',gen_random_uuid(),source,ev,ev,'present','fixed-proof',ev,ev,'check'),
        (t,c,10,unpatched,ev,'billing',gen_random_uuid(),source,ev,ev,'absent','old-proof',ev,ev,'check');
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=w;
    IF actual<>'unknown' THEN RAISE EXCEPTION 'Unattested digest credited: %',actual; END IF;
    INSERT INTO build_attestation VALUES(t,10,'old-proof',clean_builder,unpatched,source,ev,'billing',ev,ev,ev,now());
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=w;
    IF actual<>'partial' THEN RAISE EXCEPTION 'Mixed digests: %',actual; END IF;
    BEGIN
        INSERT INTO artifact_assessment (tenant_id,campaign_id,repo_id,artifact_digest,build_profile,module_name,
            assessment_id,built_sha,evaluator_bundle,fix_criteria_digest,result,provenance_ref,packaged_output_digest,
            dependency_manifest,evidence_ref,assessed_at)
        VALUES (t,c,10,fixed,ev,'billing',gen_random_uuid(),source,ev,ev,'present','fixed-proof',unpatched,ev,
            'mismatched-package',now()+interval '1 second');
        IF NOT EXISTS (SELECT 1 FROM current_workload_evidence WHERE workload_id=w AND status='unknown')
        THEN RAISE EXCEPTION 'An assessment for a different Maven package was credited'; END IF;
        RAISE EXCEPTION 'Reset package-only case' USING ERRCODE = 'P9001';
    EXCEPTION WHEN SQLSTATE 'P9001' THEN NULL; END;
    INSERT INTO workload_exclusion (tenant_id,campaign_id,repo_id,workload_id,exclusion_id,actor,reason,evidence_ref,expires_at)
        VALUES (t,c,10,w,exemption,'fixture-owner','approved exception','exception-review',now()+interval '1 week');
    IF NOT EXISTS (SELECT 1 FROM current_workload_evidence WHERE workload_id=w AND exclusion_id=exemption
        AND disposition='excluded' AND status='partial' AND generation=1 AND active_artifact_digests=ARRAY[fixed,unpatched])
        THEN RAISE EXCEPTION 'Exclusion masked status or failed to project receipt'; END IF;
    UPDATE workload_exclusion SET revoked_at=now() WHERE exclusion_id=exemption;
    IF EXISTS (SELECT 1 FROM current_workload_evidence WHERE workload_id=w AND disposition='excluded')
        THEN RAISE EXCEPTION 'Revoked exclusion still applies'; END IF;

    -- Both receipts commit before the projector runs. Their insertion order
    -- also differs from serving order. Never seed a fixed_milestone by hand.
    INSERT INTO deployment_observation VALUES (t,w,1,12,now(),now(),ARRAY[unpatched],canonical_active_set_digest(ARRAY[unpatched]),ev,'rollback'),
        (t,w,1,11,fixed_time,now(),ARRAY[fixed],canonical_active_set_digest(ARRAY[fixed]),ev,'fixed');
    PERFORM project_workload_evidence(c,10,w);
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=w AND regression AND revision=12;
    IF actual<>'regressed' OR NOT EXISTS (
        SELECT 1 FROM fixed_milestone WHERE workload_id=w AND first_fixed_at=fixed_time AND first_revision=11
    ) THEN RAISE EXCEPTION 'Fast rollback or fixed timestamp: %',actual; END IF;

    -- A corrected known assessment may create a trusted historical fix.
    BEGIN
        INSERT INTO build_attestation VALUES(t,10,'corrected-proof',clean_builder,delayed,source,ev,'billing',ev,ev,ev,now());
        INSERT INTO artifact_assessment (tenant_id,campaign_id,repo_id,artifact_digest,build_profile,module_name,
            assessment_id,built_sha,evaluator_bundle,fix_criteria_digest,result,provenance_ref,packaged_output_digest,dependency_manifest,evidence_ref)
        VALUES (t,c,10,delayed,ev,'billing',gen_random_uuid(),source,ev,ev,'absent','corrected-proof',ev,ev,'original');
        INSERT INTO deployment_observation VALUES
            (t,late,1,1,fixed_time,now(),ARRAY[delayed],canonical_active_set_digest(ARRAY[delayed]),ev,'original'),
            (t,late,1,2,now(),now(),ARRAY[unpatched],canonical_active_set_digest(ARRAY[unpatched]),ev,'rollback');
        PERFORM project_workload_evidence(c,10,late);
        INSERT INTO artifact_assessment (tenant_id,campaign_id,repo_id,artifact_digest,build_profile,module_name,
            assessment_id,built_sha,evaluator_bundle,fix_criteria_digest,result,provenance_ref,packaged_output_digest,dependency_manifest,evidence_ref,assessed_at)
        VALUES (t,c,10,delayed,ev,'billing',gen_random_uuid(),source,ev,ev,'present','corrected-proof',ev,ev,'correction',now()+interval '1 second');
        PERFORM project_workload_evidence(c,10,late);
        IF NOT EXISTS (SELECT 1 FROM finalized_observation WHERE workload_id=late AND revision=1 AND result='unfixed')
           OR NOT EXISTS (SELECT 1 FROM current_workload_evidence WHERE workload_id=late AND status='regressed')
           OR NOT EXISTS (SELECT 1 FROM fixed_milestone WHERE workload_id=late AND first_revision=1)
        THEN RAISE EXCEPTION 'Corrected known proof did not repair trusted history'; END IF;
        RAISE EXCEPTION 'Reset correction-only case' USING ERRCODE = 'P9001';
    EXCEPTION WHEN SQLSTATE 'P9001' THEN NULL; END;

    -- A higher revision can finalize before an earlier revision's proof.
    INSERT INTO deployment_observation VALUES (t,late,1,1,old_fixed_time,now(),ARRAY[delayed],canonical_active_set_digest(ARRAY[delayed]),ev,'awaits-proof'),
        (t,late,1,2,now(),now(),ARRAY[unpatched],canonical_active_set_digest(ARRAY[unpatched]),ev,'rollback');
    PERFORM project_workload_evidence(c,10,late);
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=late;
    IF actual<>'pending' THEN RAISE EXCEPTION 'Unproven past fix: %',actual; END IF;
    INSERT INTO build_attestation VALUES(t,10,'late-proof',clean_builder,delayed,source,ev,'billing',ev,ev,ev,now());
    INSERT INTO artifact_assessment (tenant_id,campaign_id,repo_id,artifact_digest,build_profile,module_name,
        assessment_id,built_sha,evaluator_bundle,fix_criteria_digest,result,provenance_ref,packaged_output_digest,dependency_manifest,evidence_ref)
    VALUES (t,c,10,delayed,ev,'billing',gen_random_uuid(),source,ev,ev,'present','late-proof',ev,ev,'check');
    PERFORM project_workload_evidence(c,10,late);
    PERFORM project_workload_evidence(c,10,late);
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=late AND regression;
    IF actual<>'regressed' OR NOT EXISTS (
        SELECT 1 FROM fixed_milestone WHERE workload_id=late AND first_fixed_at=old_fixed_time
    ) THEN RAISE EXCEPTION 'Late proof did not repair rollback classification: %',actual; END IF;

    DELETE FROM deployment_observation WHERE workload_id=late AND generation=1 AND revision=1;
    PERFORM project_workload_evidence(c,10,late);
    IF NOT EXISTS (SELECT 1 FROM current_workload_evidence WHERE workload_id=late AND status='regressed')
       OR NOT EXISTS (SELECT 1 FROM fixed_milestone WHERE workload_id=late AND first_fixed_at=old_fixed_time)
    THEN RAISE EXCEPTION 'Raw receipt retention erased regression history'; END IF;

    INSERT INTO deployment_observation VALUES (t,sibling,1,1,now(),now(),ARRAY[fixed],canonical_active_set_digest(ARRAY[fixed]),ev,'wrong-module');
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=sibling;
    IF actual<>'unknown' THEN RAISE EXCEPTION 'Sibling module credited: %',actual; END IF;
    INSERT INTO build_attestation VALUES(t,10,'unaffected-proof',clean_builder,unaffected,source,ev,'ledger',ev,ev,ev,now());
    INSERT INTO artifact_assessment (tenant_id,campaign_id,repo_id,artifact_digest,build_profile,module_name,
        assessment_id,built_sha,evaluator_bundle,fix_criteria_digest,result,provenance_ref,packaged_output_digest,dependency_manifest,evidence_ref)
    VALUES (t,c,10,unaffected,ev,'ledger',gen_random_uuid(),source,ev,ev,'unaffected','unaffected-proof',ev,ev,'no-dependency');
    INSERT INTO deployment_observation VALUES (t,sibling,1,2,now(),now(),ARRAY[unaffected],canonical_active_set_digest(ARRAY[unaffected]),ev,'unaffected');
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=sibling;
    IF actual<>'unaffected' THEN RAISE EXCEPTION 'Affirmatively unaffected sibling: %',actual; END IF;
    BEGIN
        INSERT INTO deployment_observation VALUES (t,w,1,12,now(),now(),ARRAY[fixed],canonical_active_set_digest(ARRAY[fixed]),ev,'conflict');
        RAISE EXCEPTION 'Accepted conflicting revision';
    EXCEPTION WHEN unique_violation THEN NULL; END;

    UPDATE workload SET reporter_generation=2 WHERE workload_id=w;
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=w;
    IF actual<>'unknown' THEN RAISE EXCEPTION 'Handover reused old proof'; END IF;
    INSERT INTO deployment_observation VALUES (t,w,2,1,now()-interval '1 hour',now(),ARRAY[fixed],canonical_active_set_digest(ARRAY[fixed]),ev,'stale');
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=w;
    IF actual<>'unknown' THEN RAISE EXCEPTION 'Stale receipt: %',actual; END IF;
    INSERT INTO workload_heartbeat VALUES (t,w,2,1,canonical_active_set_digest(ARRAY[fixed]),now());
    BEGIN
        UPDATE workload_heartbeat SET last_observed_at=now()-interval '30 seconds' WHERE workload_id=w;
        RAISE EXCEPTION 'An older heartbeat reduced current freshness';
    EXCEPTION WHEN check_violation THEN NULL; END;
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=w;
    IF actual<>'fixed' THEN RAISE EXCEPTION 'Authenticated heartbeat failed to renew freshness: %',actual; END IF;
    PERFORM project_workload_evidence(c,10,w);
    IF NOT EXISTS (
        SELECT 1 FROM finalized_observation WHERE workload_id=w AND generation=2 AND revision=1 AND result='fixed'
    ) THEN RAISE EXCEPTION 'Heartbeat kept the current view fresh but failed to qualify historical projection'; END IF;
    BEGIN
        DELETE FROM deployment_observation WHERE workload_id=w AND generation=2 AND revision=1;
        RAISE EXCEPTION 'Retention removed the current active set';
    EXCEPTION WHEN check_violation THEN NULL; END;
    BEGIN
        UPDATE workload SET retired_at=now(),retirement_reason='Decommissioned',config_revision=config_revision+1
            WHERE workload_id=w;
        IF NOT EXISTS (SELECT 1 FROM current_workload_evidence WHERE workload_id=w AND status='unknown')
        THEN RAISE EXCEPTION 'Retired workload remained live'; END IF;
        BEGIN
            INSERT INTO deployment_observation VALUES (t,w,2,2,now(),now(),ARRAY[fixed],
                canonical_active_set_digest(ARRAY[fixed]),ev,'retired-reporter');
            RAISE EXCEPTION 'Accepted an observation after retirement';
        EXCEPTION WHEN check_violation THEN NULL; END;
        RAISE EXCEPTION 'Reset retirement-only case' USING ERRCODE = 'P9001';
    EXCEPTION WHEN SQLSTATE 'P9001' THEN NULL; END;
    UPDATE trusted_builder SET revoked_at=now() WHERE builder_id=builder;
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=w;
    IF actual<>'unknown' THEN RAISE EXCEPTION 'Revoked builder: %',actual; END IF;
    INSERT INTO deployment_observation VALUES (t,w,2,2,now(),now(),ARRAY[unpatched],canonical_active_set_digest(ARRAY[unpatched]),ev,'clean-unpatched');
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=w;
    IF actual<>'pending' THEN RAISE EXCEPTION 'Revoked historical proof caused regression: %',actual; END IF;
    PERFORM project_workload_evidence(c,10,w);
    IF EXISTS (SELECT 1 FROM fixed_milestone WHERE workload_id=w)
        THEN RAISE EXCEPTION 'Revoked proof left a cached fixed milestone'; END IF;
    IF NOT EXISTS (SELECT 1 FROM finalized_observation WHERE workload_id=w AND result='fixed')
        THEN RAISE EXCEPTION 'Revocation discarded historical audit events'; END IF;
    IF NOT EXISTS (SELECT 1 FROM fixed_milestone WHERE workload_id=late) THEN
        RAISE EXCEPTION 'Evaluator withdrawal test lacks a pre-existing trusted milestone';
    END IF;
    UPDATE bundle_approval SET withdrawn_at=now() WHERE tenant_id=t AND bundle_digest=ev AND purpose='evaluator';
    IF EXISTS (SELECT 1 FROM trusted_fixed_history(t,c,10,late,'billing',ev,ev,ev)) THEN
        RAISE EXCEPTION 'Withdrawn evaluator still supplies trusted history';
    END IF;
    PERFORM project_workload_evidence(c,10,late);
    IF EXISTS (SELECT 1 FROM fixed_milestone WHERE workload_id=late) THEN
        RAISE EXCEPTION 'Projection kept a withdrawn evaluator milestone';
    END IF;
    SELECT status INTO STRICT actual FROM current_workload_evidence WHERE workload_id=w;
    IF actual<>'unknown' THEN RAISE EXCEPTION 'Withdrawn evaluator: %',actual; END IF;

    PERFORM set_config('graft.tenant_id',gen_random_uuid()::text,true);
    IF EXISTS (SELECT 1 FROM current_workload_evidence) OR EXISTS (SELECT 1 FROM campaign_scope)
        OR EXISTS (SELECT 1 FROM pr_head_verification) OR EXISTS (SELECT 1 FROM finalized_observation)
        THEN RAISE EXCEPTION 'Evidence crossed tenant boundary'; END IF;
END;
$cases$;

RESET ROLE;
SET LOCAL ROLE graft_reader;
SELECT set_config('graft.tenant_id','00000000-0000-4000-8000-000000000001',true);
DO $reader$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM current_workload_evidence) THEN RAISE EXCEPTION 'Reader cannot see its tenant'; END IF;
    BEGIN
        UPDATE workload SET service_name='unauthorized';
        RAISE EXCEPTION 'Reader can modify a workload';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    PERFORM set_config('graft.tenant_id',gen_random_uuid()::text,true);
    IF EXISTS (SELECT 1 FROM current_workload_evidence) THEN RAISE EXCEPTION 'Reader crossed tenant boundary'; END IF;
END;
$reader$;

SET LOCAL ROLE graft_reporter;
SELECT set_config('graft.tenant_id','00000000-0000-4000-8000-000000000001',true);
DO $reporter$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM deployment_observation) THEN RAISE EXCEPTION 'Reporter cannot read receipt'; END IF;
    BEGIN
        UPDATE deployment_observation SET evidence_ref='unauthorized';
        RAISE EXCEPTION 'Reporter can rewrite immutable receipts';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    BEGIN
        PERFORM 1 FROM attempt_artifact;
        RAISE EXCEPTION 'Reporter can access source-derived artifacts';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END;
$reporter$;

SET LOCAL ROLE graft_worker;
DO $worker$
BEGIN
    IF (SELECT array_agg(job_class) FROM work_item) IS DISTINCT FROM ARRAY['bulk_verify']::text[] THEN
        RAISE EXCEPTION 'Runner can lease work outside its class';
    END IF;
    BEGIN
        INSERT INTO work_item (tenant_id,job_id,operation_key,kind,job_class,payload,state)
        VALUES (current_setting('graft.tenant_id')::uuid,gen_random_uuid(),'bad','project','evidence','{}','queued');
        RAISE EXCEPTION 'Runner queued an evidence job';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END;
$worker$;

SET LOCAL ROLE graft_projector;
DO $projector$
DECLARE selected record;
BEGIN
    IF (SELECT array_agg(job_class) FROM work_item) IS DISTINCT FROM ARRAY['evidence']::text[] THEN
        RAISE EXCEPTION 'Projector can lease work outside its class';
    END IF;
    SELECT campaign_id,repo_id,workload_id INTO selected FROM target_workload LIMIT 1;
    PERFORM project_workload_evidence(selected.campaign_id,selected.repo_id,selected.workload_id);
END;
$projector$;

SET LOCAL ROLE graft_signer;
DO $signer$
DECLARE receipt evidence_snapshot%ROWTYPE;
BEGIN
    SELECT * INTO STRICT receipt FROM evidence_snapshot;
    IF complete_evidence_snapshot(receipt.snapshot_id,('sha256:'||repeat('0',64))::sha256_digest,'wrong','export')
        THEN RAISE EXCEPTION 'Signer completed a different digest'; END IF;
    IF NOT complete_evidence_snapshot(receipt.snapshot_id,receipt.payload_digest,'signature','signed-export')
        THEN RAISE EXCEPTION 'Signer could not complete its tenant snapshot'; END IF;
    IF complete_evidence_snapshot(receipt.snapshot_id,receipt.payload_digest,'replacement','other-export')
        THEN RAISE EXCEPTION 'Signer replaced completed signing metadata'; END IF;
    BEGIN
        UPDATE evidence_snapshot SET canonical_payload=convert_to('{}','UTF8');
        RAISE EXCEPTION 'Signer can rewrite canonical bytes';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END;
$signer$;

SET LOCAL ROLE graft_architecture_reader;
DO $immutability$
BEGIN
    BEGIN
        UPDATE evidence_snapshot SET signature_ref='replacement' WHERE signed_at IS NOT NULL;
        RAISE EXCEPTION 'Completed snapshot signing metadata is mutable';
    EXCEPTION WHEN check_violation THEN NULL; END;
END;
$immutability$;
ROLLBACK;
