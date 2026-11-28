-- Apply after production.sql. Service login identities inherit only their assigned
-- role. The application authenticates actors and binds transaction-local tenant context.
BEGIN;
SET LOCAL search_path TO graft, pg_catalog;
DO $roles$
DECLARE role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY[
        'graft_reader','graft_command','graft_ingress','graft_reporter','graft_worker',
        'graft_publisher','graft_projector','graft_signer','graft_retention','graft_approver',
        'graft_quarantine'
    ] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOBYPASSRLS',role_name);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname=role_name AND (rolcanlogin OR rolsuper OR rolbypassrls)) THEN
            RAISE EXCEPTION 'Unsafe Graft runtime role %',role_name;
        END IF;
    END LOOP;
END;
$roles$;

GRANT USAGE ON SCHEMA graft TO graft_reader,graft_command,graft_ingress,graft_reporter,
    graft_worker,graft_publisher,graft_projector,graft_signer,graft_retention,graft_approver;
GRANT USAGE ON SCHEMA graft_internal TO graft_quarantine;
GRANT INSERT, SELECT ON graft_internal.inbound_quarantine TO graft_quarantine;

GRANT SELECT ON tenant,membership,installation,repository,repo_grant,package_policy,build_profile,
    build_profile_module,workload,campaign,target,target_workload,campaign_scope,campaign_inventory_gap,
    attempt,attempt_artifact,pull_request,pr_head_verification,review_decision,trusted_builder,build_attestation,
    artifact_assessment,workload_exclusion,deployment_observation,workload_heartbeat,bundle_approval,
    finalized_observation,fixed_milestone,current_workload_evidence,evidence_snapshot TO graft_reader;
GRANT graft_reader TO graft_command,graft_worker,graft_publisher,graft_projector;
GRANT EXECUTE ON FUNCTION read_campaign_summaries(text,text) TO graft_reader;
GRANT INSERT ON campaign,target,target_workload,campaign_inventory_gap,campaign_scope,
    command_receipt,audit_event,review_decision,workload_exclusion,evidence_snapshot,work_item,
    installation,repository,workload,trusted_builder,repo_grant,package_policy,build_profile,build_profile_module TO graft_command;
GRANT SELECT ON command_receipt,work_item TO graft_command;
GRANT UPDATE ON campaign,target,target_workload,workload,tenant,repo_grant,installation,repository TO graft_command;
GRANT UPDATE (revoked_at) ON workload_exclusion,trusted_builder TO graft_command;
GRANT DELETE ON target,target_workload,campaign_inventory_gap,repo_grant TO graft_command;

GRANT SELECT, INSERT ON inbound_event TO graft_ingress;
GRANT INSERT ON work_item TO graft_ingress,graft_reporter;
GRANT SELECT ON workload,deployment_observation,workload_heartbeat TO graft_reporter;
GRANT INSERT ON deployment_observation,workload_heartbeat TO graft_reporter;
GRANT UPDATE (last_observed_at) ON workload_heartbeat TO graft_reporter;

GRANT SELECT, INSERT, UPDATE ON work_item TO graft_worker;
GRANT SELECT, INSERT, UPDATE ON work_item TO graft_publisher,graft_projector;
CREATE POLICY runner_job_reads ON work_item AS RESTRICTIVE FOR SELECT TO graft_worker
    USING (job_class IN ('interactive_preview','bulk_verify'));
CREATE POLICY runner_job_updates ON work_item AS RESTRICTIVE FOR UPDATE TO graft_worker
    USING (job_class IN ('interactive_preview','bulk_verify'));
CREATE POLICY runner_job_inserts ON work_item AS RESTRICTIVE FOR INSERT TO graft_worker
    WITH CHECK (job_class IN ('interactive_preview','bulk_verify','publication'));
CREATE POLICY publisher_job_reads ON work_item AS RESTRICTIVE FOR SELECT TO graft_publisher
    USING (job_class='publication');
CREATE POLICY publisher_job_updates ON work_item AS RESTRICTIVE FOR UPDATE TO graft_publisher
    USING (job_class='publication');
CREATE POLICY publisher_job_inserts ON work_item AS RESTRICTIVE FOR INSERT TO graft_publisher
    WITH CHECK (job_class IN ('publication','bulk_verify'));
CREATE POLICY projector_jobs ON work_item AS RESTRICTIVE TO graft_projector
    USING (job_class IN ('evidence','export'));
CREATE POLICY reporter_jobs ON work_item AS RESTRICTIVE FOR INSERT TO graft_reporter
    WITH CHECK (job_class='evidence');
GRANT INSERT, UPDATE ON attempt TO graft_worker;
GRANT INSERT ON attempt_artifact,audit_event,usage_entry TO graft_worker;
GRANT UPDATE (decision,indexed_sha,index_manifest,decision_evidence) ON target TO graft_worker;
GRANT UPDATE (seed_before,seed_after,preview_digest,preview_manifest_ref,preview_evaluator_bundle,
    preview_summary,fix_criteria,fix_criteria_digest,revision) ON campaign TO graft_worker;
GRANT SELECT, INSERT, UPDATE ON publication_lane TO graft_publisher;
GRANT INSERT, UPDATE ON pull_request TO graft_publisher;
GRANT INSERT ON pr_head_verification,audit_event TO graft_publisher;

GRANT INSERT ON build_attestation,artifact_assessment,finalized_observation TO graft_projector;
GRANT SELECT, INSERT, UPDATE ON projection_cursor TO graft_projector;
GRANT INSERT, UPDATE, DELETE ON fixed_milestone TO graft_projector;
REVOKE ALL ON FUNCTION project_workload_evidence(uuid,bigint,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION project_workload_evidence(uuid,bigint,uuid) TO graft_projector;

GRANT SELECT ON evidence_snapshot TO graft_signer;
GRANT EXECUTE ON FUNCTION complete_evidence_snapshot(uuid,sha256_digest,text,text) TO graft_signer;
GRANT SELECT, INSERT ON bundle_approval TO graft_approver;
GRANT SELECT, INSERT ON command_receipt TO graft_approver;
GRANT UPDATE (withdrawn_at) ON bundle_approval TO graft_approver;
GRANT INSERT ON audit_event TO graft_approver;

GRANT SELECT ON workload,deployment_observation,workload_heartbeat,finalized_observation,
    target_workload,campaign_scope TO graft_retention;
GRANT DELETE ON workload_heartbeat,deployment_observation,inbound_event,command_receipt TO graft_retention;
COMMIT;
