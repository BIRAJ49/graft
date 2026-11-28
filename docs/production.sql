-- Apply after schema.sql. PostgreSQL 15+ provides security-invoker views.
-- Runtime grants are provisioned with the service identities in operations.md.
BEGIN;
SET LOCAL search_path TO graft, public;

CREATE TABLE repo_grant (
    tenant_id uuid NOT NULL,
    issuer text NOT NULL,
    subject text NOT NULL,
    repo_id bigint NOT NULL,
    level text NOT NULL CHECK (level IN ('read', 'review', 'manage')),
    PRIMARY KEY (tenant_id, issuer, subject, repo_id),
    FOREIGN KEY (tenant_id, issuer, subject) REFERENCES membership,
    FOREIGN KEY (tenant_id, repo_id) REFERENCES repository
);

CREATE TABLE bundle_approval (
    tenant_id uuid NOT NULL REFERENCES tenant,
    purpose text NOT NULL CHECK (purpose IN ('ranker', 'rule_baseline', 'evaluator')),
    bundle_digest sha256_digest NOT NULL,
    signature_ref text NOT NULL,
    evaluation_ref text NOT NULL,
    manifest_ref text NOT NULL,
    operation_families text[] NOT NULL CHECK (cardinality(operation_families) BETWEEN 1 AND 64),
    approved_at timestamptz NOT NULL DEFAULT now(),
    withdrawn_at timestamptz,
    PRIMARY KEY (tenant_id, purpose, bundle_digest),
    CHECK (withdrawn_at IS NULL OR withdrawn_at >= approved_at)
);
ALTER TABLE attempt ADD CONSTRAINT attempt_approved_engine
    FOREIGN KEY (tenant_id, engine_kind, engine_bundle) REFERENCES bundle_approval;
ALTER TABLE campaign ADD COLUMN preview_evaluator_purpose text GENERATED ALWAYS AS ('evaluator'::text) STORED,
    ADD COLUMN selected_shadow_purpose text GENERATED ALWAYS AS ('ranker'::text) STORED,
    ADD CONSTRAINT preview_approved_evaluator
        FOREIGN KEY (tenant_id, preview_evaluator_purpose, preview_evaluator_bundle) REFERENCES bundle_approval,
    ADD FOREIGN KEY (tenant_id, selected_engine_kind, selected_engine_bundle) REFERENCES bundle_approval,
    ADD FOREIGN KEY (tenant_id, selected_shadow_purpose, selected_shadow_ranker_bundle) REFERENCES bundle_approval;

CREATE TABLE trusted_builder (
    tenant_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    builder_id uuid NOT NULL,
    issuer text NOT NULL,
    subject text NOT NULL,
    trust_policy_digest sha256_digest NOT NULL,
    revoked_at timestamptz,
    PRIMARY KEY (tenant_id, repo_id, builder_id),
    FOREIGN KEY (tenant_id, repo_id) REFERENCES repository
);

-- One verified subject per row. A multi-subject attestation produces a
-- separate stable reference for each subject covered by its signature.
CREATE TABLE build_attestation (
    tenant_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    attestation_ref text NOT NULL,
    builder_id uuid NOT NULL,
    artifact_digest sha256_digest NOT NULL,
    built_sha git_sha NOT NULL,
    build_profile sha256_digest NOT NULL,
    module_name text NOT NULL,
    envelope_digest sha256_digest NOT NULL,
    packaged_output_digest sha256_digest NOT NULL,
    dependency_manifest sha256_digest NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, repo_id, attestation_ref),
    FOREIGN KEY (tenant_id, repo_id, builder_id) REFERENCES trusted_builder,
    FOREIGN KEY (tenant_id, repo_id, build_profile, module_name) REFERENCES build_profile_module
);

CREATE TABLE campaign_scope (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    scope_digest sha256_digest NOT NULL,
    manifest_ref text NOT NULL,
    evaluator_purpose text GENERATED ALWAYS AS ('evaluator'::text) STORED,
    evaluator_bundle sha256_digest NOT NULL,
    engine_kind text NOT NULL CHECK (engine_kind IN ('rule_baseline','ranker')),
    engine_bundle sha256_digest NOT NULL,
    shadow_ranker_purpose text GENERATED ALWAYS AS ('ranker'::text) STORED,
    shadow_ranker_bundle sha256_digest,
    fix_criteria jsonb NOT NULL,
    fix_criteria_digest sha256_digest NOT NULL,
    sealed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, campaign_id),
    FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaign,
    FOREIGN KEY (tenant_id, evaluator_purpose, evaluator_bundle) REFERENCES bundle_approval,
    FOREIGN KEY (tenant_id, engine_kind, engine_bundle) REFERENCES bundle_approval,
    FOREIGN KEY (tenant_id, shadow_ranker_purpose, shadow_ranker_bundle) REFERENCES bundle_approval
);

CREATE FUNCTION validate_scope_seal() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = graft, pg_temp AS $$
BEGIN
    IF NEW.tenant_id IS DISTINCT FROM NULLIF(current_setting('graft.tenant_id',true),'')::uuid THEN
        RAISE EXCEPTION 'Scope tenant context does not match' USING ERRCODE = '23514';
    END IF;
    PERFORM 1 FROM campaign c
    WHERE (c.tenant_id,c.campaign_id)=(NEW.tenant_id,NEW.campaign_id) AND c.state='draft'
        AND c.seed_before IS NOT NULL AND c.seed_after IS NOT NULL
        AND c.preview_digest=NEW.scope_digest AND c.fix_criteria_digest=NEW.fix_criteria_digest
        AND c.preview_manifest_ref=NEW.manifest_ref AND c.preview_evaluator_bundle=NEW.evaluator_bundle
        AND c.fix_criteria=NEW.fix_criteria
        AND c.selected_engine_kind=NEW.engine_kind
        AND c.selected_engine_bundle=NEW.engine_bundle
        AND c.selected_shadow_ranker_bundle IS NOT DISTINCT FROM NEW.shadow_ranker_bundle
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Scope requires a matching resolved draft preview' USING ERRCODE = '23514';
    END IF;
    PERFORM 1 FROM bundle_approval b WHERE b.tenant_id=NEW.tenant_id AND b.purpose='evaluator'
        AND b.bundle_digest=NEW.evaluator_bundle AND b.withdrawn_at IS NULL FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Scope requires an approved evaluator' USING ERRCODE = '23514';
    END IF;
    PERFORM 1 FROM bundle_approval b WHERE b.tenant_id=NEW.tenant_id
        AND b.purpose=NEW.engine_kind AND b.bundle_digest=NEW.engine_bundle AND b.withdrawn_at IS NULL FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Scope requires an approved engine' USING ERRCODE = '23514';
    END IF;
    IF NEW.shadow_ranker_bundle IS NOT NULL THEN
        PERFORM 1 FROM bundle_approval b WHERE b.tenant_id=NEW.tenant_id AND b.purpose='ranker'
            AND b.bundle_digest=NEW.shadow_ranker_bundle AND b.withdrawn_at IS NULL FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Scope requires an approved shadow ranker' USING ERRCODE = '23514';
        END IF;
    END IF;
    IF EXISTS (
        SELECT 1 FROM campaign_inventory_gap g
        JOIN target_workload tw USING (tenant_id,campaign_id,repo_id)
        JOIN workload w USING (tenant_id,repo_id,workload_id)
        WHERE (g.tenant_id,g.campaign_id)=(NEW.tenant_id,NEW.campaign_id)
          AND (g.inventory_key,g.environment)=(w.service_name,w.environment)
    ) THEN
        RAISE EXCEPTION 'Mapped and unmapped workload inventory must be disjoint' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER seal_resolved_preview BEFORE INSERT ON campaign_scope
    FOR EACH ROW EXECUTE FUNCTION validate_scope_seal();

CREATE FUNCTION require_sealed_attempt_engine() RETURNS trigger
LANGUAGE plpgsql SET search_path = graft, pg_temp AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM campaign_scope sc
        JOIN campaign c USING (tenant_id,campaign_id)
        JOIN bundle_approval b ON b.tenant_id=sc.tenant_id AND b.purpose=sc.engine_kind
            AND b.bundle_digest=sc.engine_bundle AND b.withdrawn_at IS NULL
        WHERE (sc.tenant_id,sc.campaign_id)=(NEW.tenant_id,NEW.campaign_id)
          AND sc.engine_kind=NEW.engine_kind AND sc.engine_bundle=NEW.engine_bundle
          AND c.policy_digest=NEW.policy_digest
    ) THEN
        RAISE EXCEPTION 'Attempt requires the approved campaign engine and policy' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER sealed_attempt_engine BEFORE INSERT ON attempt
    FOR EACH ROW EXECUTE FUNCTION require_sealed_attempt_engine();

CREATE TABLE campaign_inventory_gap (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    inventory_key text NOT NULL CHECK (inventory_key <> ''),
    environment text NOT NULL CHECK (environment <> ''),
    PRIMARY KEY (tenant_id, campaign_id, repo_id, inventory_key, environment),
    FOREIGN KEY (tenant_id, campaign_id, repo_id) REFERENCES target
);

CREATE TABLE publication_lane (
    tenant_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    base_branch text NOT NULL,
    intent_pr_id uuid,
    writer_epoch bigint NOT NULL CHECK (writer_epoch > 0),
    PRIMARY KEY (tenant_id, repo_id, base_branch),
    FOREIGN KEY (tenant_id, repo_id) REFERENCES repository,
    FOREIGN KEY (tenant_id, intent_pr_id) REFERENCES pull_request
);

CREATE TABLE workload_exclusion (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    workload_id uuid NOT NULL,
    exclusion_id uuid NOT NULL,
    actor text NOT NULL,
    reason text NOT NULL,
    evidence_ref text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    PRIMARY KEY (tenant_id, exclusion_id),
    FOREIGN KEY (tenant_id, campaign_id, repo_id, workload_id) REFERENCES target_workload,
    CHECK (expires_at > created_at),
    CHECK (revoked_at IS NULL OR revoked_at >= created_at)
);
CREATE INDEX workload_active_exclusions ON workload_exclusion (tenant_id,campaign_id,repo_id,workload_id,created_at DESC)
    WHERE revoked_at IS NULL;

CREATE TABLE projection_cursor (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    workload_id uuid NOT NULL,
    last_projected_generation bigint NOT NULL DEFAULT 0,
    last_projected_revision bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, campaign_id, repo_id, workload_id),
    FOREIGN KEY (tenant_id, campaign_id, repo_id, workload_id) REFERENCES target_workload
);

CREATE TABLE finalized_observation (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    workload_id uuid NOT NULL,
    generation bigint NOT NULL,
    revision bigint NOT NULL,
    -- Capture the original classification for audit. Trust-aware reads
    -- evaluate all compact rows against the latest proof.
    result text NOT NULL CHECK (result IN ('fixed', 'unaffected', 'partial', 'unfixed', 'unknown')),
    observed_at timestamptz NOT NULL,
    evidence_ref text NOT NULL,
    artifact_digests sha256_digest[] NOT NULL,
    PRIMARY KEY (tenant_id, campaign_id, repo_id, workload_id, generation, revision),
    FOREIGN KEY (tenant_id, campaign_id, repo_id, workload_id) REFERENCES projection_cursor
);

CREATE FUNCTION protect_observation_retention() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = graft, pg_temp AS $$
DECLARE
    active_generation bigint;
BEGIN
    IF OLD.tenant_id IS DISTINCT FROM NULLIF(current_setting('graft.tenant_id',true),'')::uuid THEN
        RAISE EXCEPTION 'Retention tenant context does not match' USING ERRCODE = '23514';
    END IF;
    SELECT reporter_generation INTO active_generation FROM workload
    WHERE (tenant_id,workload_id)=(OLD.tenant_id,OLD.workload_id)
      AND retired_at IS NULL FOR UPDATE;
    IF active_generation=OLD.generation AND NOT EXISTS (
        SELECT 1 FROM deployment_observation d
        WHERE (d.tenant_id,d.workload_id,d.generation)=(OLD.tenant_id,OLD.workload_id,OLD.generation)
          AND d.revision>OLD.revision
    ) THEN
        RAISE EXCEPTION 'Retention must preserve the current active-set receipt' USING ERRCODE = '23514';
    END IF;
    IF EXISTS (
        SELECT 1 FROM target_workload tw JOIN campaign_scope sc USING (tenant_id,campaign_id)
        WHERE (tw.tenant_id,tw.workload_id)=(OLD.tenant_id,OLD.workload_id)
          AND NOT EXISTS (
              SELECT 1 FROM finalized_observation f
              WHERE (f.tenant_id,f.campaign_id,f.repo_id,f.workload_id,f.generation,f.revision)
                    = (tw.tenant_id,tw.campaign_id,tw.repo_id,tw.workload_id,OLD.generation,OLD.revision)
          )
    ) THEN
        RAISE EXCEPTION 'Archive the receipt for all sealed campaigns before retention' USING ERRCODE = '23514';
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER preserve_observation_evidence BEFORE DELETE ON deployment_observation
    FOR EACH ROW EXECUTE FUNCTION protect_observation_retention();

CREATE TABLE fixed_milestone (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    workload_id uuid NOT NULL,
    first_fixed_at timestamptz NOT NULL,
    first_generation bigint NOT NULL,
    first_revision bigint NOT NULL,
    evidence_ref text NOT NULL,
    PRIMARY KEY (tenant_id, campaign_id, repo_id, workload_id),
    FOREIGN KEY (tenant_id, campaign_id, repo_id, workload_id) REFERENCES projection_cursor
);

CREATE TABLE evidence_snapshot (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    snapshot_id uuid NOT NULL,
    campaign_revision bigint NOT NULL CHECK (campaign_revision > 0),
    captured_at timestamptz NOT NULL DEFAULT now(),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    canonical_payload bytea NOT NULL,
    payload_digest sha256_digest NOT NULL,
    signature_ref text,
    artifact_ref text,
    signed_at timestamptz,
    PRIMARY KEY (tenant_id, snapshot_id),
    FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaign_scope,
    CHECK (payload = convert_from(canonical_payload, 'UTF8')::jsonb),
    CHECK (payload_digest = ('sha256:' || encode(sha256(canonical_payload), 'hex'))),
    CHECK ((signature_ref IS NULL) = (signed_at IS NULL)),
    CHECK ((artifact_ref IS NULL) = (signed_at IS NULL)),
    CHECK (payload->>'snapshot_id' IS NOT DISTINCT FROM snapshot_id::text),
    CHECK (payload->>'campaign_id' IS NOT DISTINCT FROM campaign_id::text),
    CHECK (payload->>'campaign_revision' IS NOT DISTINCT FROM campaign_revision::text),
    CHECK (payload->>'coverage_basis' IS NOT DISTINCT FROM 'approved_campaign_scope')
);
CREATE INDEX snapshot_by_campaign ON evidence_snapshot (tenant_id, campaign_id, captured_at DESC);

CREATE FUNCTION snapshot_counts_match(body jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT SET search_path = graft, pg_temp AS $$
    WITH workloads AS (
        SELECT item,
               CASE WHEN item->>'disposition'='excluded' THEN 'excluded'
                    WHEN item->>'status' IN ('fixed','unaffected') THEN item->>'status'
                    ELSE 'unresolved' END AS bucket
        FROM jsonb_array_elements(body->'workloads') AS entry(item)
    ), totals AS (
        SELECT count(*) AS workloads, count(DISTINCT item->>'workload_id') AS unique_workloads,
               count(*) FILTER (WHERE bucket='fixed') AS fixed,
               count(*) FILTER (WHERE bucket='unaffected') AS unaffected,
               count(*) FILTER (WHERE bucket='excluded') AS excluded,
               count(*) FILTER (WHERE bucket='unresolved') AS unresolved
        FROM workloads
    ), missing_repositories AS (
        SELECT item #>> '{}' AS repo_id
        FROM jsonb_array_elements(body->'unmapped_repo_ids') AS entry(item)
    ), missing_workloads AS (
        SELECT item->>'repo_id' AS repo_id, item->>'inventory_key' AS inventory_key,
               item->>'environment' AS environment
        FROM jsonb_array_elements(body->'unmapped_workloads') AS entry(item)
    ), gaps AS (
        SELECT (SELECT count(*) FROM missing_repositories) + (SELECT count(*) FROM missing_workloads) AS missing,
               (SELECT count(*)=count(DISTINCT repo_id) FROM missing_repositories)
               AND NOT EXISTS (
                   SELECT 1 FROM missing_repositories r
                   WHERE EXISTS (SELECT 1 FROM missing_workloads m WHERE m.repo_id=r.repo_id)
                      OR EXISTS (SELECT 1 FROM workloads w WHERE w.item->>'repo_id'=r.repo_id)
               )
               AND NOT EXISTS (
                   SELECT 1 FROM missing_workloads
                   GROUP BY repo_id,inventory_key,environment
                   HAVING count(*)>1 OR repo_id IS NULL OR inventory_key IS NULL OR environment IS NULL
               ) AS disjoint
    )
    SELECT COALESCE(workloads=unique_workloads AND body->'counts'=jsonb_build_object(
        'denominator',workloads+missing, 'fixed',fixed, 'unaffected',unaffected,
        'excluded',excluded, 'unresolved',unresolved+missing
    ) AND disjoint AND jsonb_typeof(body->'workloads')='array'
      AND jsonb_typeof(body->'unmapped_repo_ids')='array'
      AND jsonb_typeof(body->'unmapped_workloads')='array',false)
    FROM totals CROSS JOIN gaps
$$;
ALTER TABLE evidence_snapshot ADD CHECK (snapshot_counts_match(payload));

CREATE FUNCTION guard_snapshot_completion() RETURNS trigger
LANGUAGE plpgsql SET search_path = graft, pg_temp AS $$
BEGIN
    IF (TG_OP='INSERT' AND NEW.signed_at IS NOT NULL)
        OR (TG_OP='UPDATE' AND (
            OLD.signed_at IS NOT NULL OR NEW.signed_at IS NULL
            OR (to_jsonb(OLD)-ARRAY['signature_ref','artifact_ref','signed_at'])
               IS DISTINCT FROM (to_jsonb(NEW)-ARRAY['signature_ref','artifact_ref','signed_at'])
        ))
    THEN
        RAISE EXCEPTION 'Snapshot bytes are immutable and signing may complete only once' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER sign_snapshot_once BEFORE INSERT OR UPDATE ON evidence_snapshot
    FOR EACH ROW EXECUTE FUNCTION guard_snapshot_completion();

CREATE FUNCTION complete_evidence_snapshot(p_snapshot uuid, p_payload sha256_digest,
    p_signature text, p_artifact text) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = graft, pg_temp AS $$
    WITH completed AS (
        UPDATE evidence_snapshot SET signature_ref=p_signature, artifact_ref=p_artifact, signed_at=statement_timestamp()
        WHERE tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
          AND snapshot_id=p_snapshot AND payload_digest=p_payload AND signed_at IS NULL
        RETURNING 1
    )
    SELECT EXISTS (SELECT 1 FROM completed)
$$;
REVOKE ALL ON FUNCTION complete_evidence_snapshot(uuid,sha256_digest,text,text) FROM PUBLIC;

CREATE TABLE usage_entry (
    tenant_id uuid NOT NULL,
    job_id uuid NOT NULL,
    unit text NOT NULL CHECK (unit IN ('sandbox_ms','inference_ms','stored_byte_hours')),
    quantity bigint NOT NULL CHECK (quantity >= 0),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, job_id, unit),
    FOREIGN KEY (tenant_id, job_id) REFERENCES work_item
);

-- Lock the same parent that activation locks. Target decisions and index
-- updates stay writable, while membership and approved build inputs freeze.
CREATE FUNCTION guard_scope_membership() RETURNS trigger
LANGUAGE plpgsql SET search_path = graft, pg_temp AS $$
DECLARE
    t uuid;
    c uuid;
BEGIN
    IF TG_OP = 'DELETE' THEN t := OLD.tenant_id; c := OLD.campaign_id;
    ELSE t := NEW.tenant_id; c := NEW.campaign_id; END IF;
    IF TG_TABLE_NAME = 'campaign' THEN
        IF OLD.state <> 'draft' THEN
            RAISE EXCEPTION 'Campaign inputs are editable only in a draft' USING ERRCODE = '23514';
        END IF;
    END IF;
    IF TG_TABLE_NAME <> 'campaign' AND TG_OP = 'UPDATE' THEN
        IF (OLD.tenant_id, OLD.campaign_id, OLD.repo_id)
            IS DISTINCT FROM (NEW.tenant_id, NEW.campaign_id, NEW.repo_id) THEN
            RAISE EXCEPTION 'Target identity is immutable' USING ERRCODE = '23514';
        END IF;
    END IF;
    PERFORM 1 FROM campaign WHERE tenant_id = t AND campaign_id = c FOR UPDATE;
    IF EXISTS (SELECT 1 FROM campaign_scope WHERE tenant_id = t AND campaign_id = c) THEN
        RAISE EXCEPTION 'Campaign scope already sealed' USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER freeze_targets BEFORE INSERT OR DELETE OR UPDATE OF
    tenant_id,campaign_id,repo_id,branch,build_profile,required_checks ON target
    FOR EACH ROW EXECUTE FUNCTION guard_scope_membership();
CREATE TRIGGER freeze_workloads BEFORE INSERT OR DELETE OR UPDATE ON target_workload
    FOR EACH ROW EXECUTE FUNCTION guard_scope_membership();
CREATE TRIGGER freeze_inventory_gaps BEFORE INSERT OR DELETE OR UPDATE ON campaign_inventory_gap
    FOR EACH ROW EXECUTE FUNCTION guard_scope_membership();

CREATE TRIGGER freeze_campaign_inputs BEFORE UPDATE OF seed_repo_id,seed_pr_number,seed_before,seed_after,
    seed_selection,library_coordinate,target_version,predecessor_id,preview_digest,preview_summary,
    preview_manifest_ref,preview_evaluator_bundle,
    policy_snapshot,policy_digest,selected_engine_kind,selected_engine_bundle,
    selected_shadow_ranker_bundle,fix_criteria,fix_criteria_digest ON campaign
    FOR EACH ROW EXECUTE FUNCTION guard_scope_membership();

CREATE FUNCTION require_campaign_scope() RETURNS trigger
LANGUAGE plpgsql SET search_path = graft, pg_temp AS $$
BEGIN
    IF TG_OP='UPDATE' AND OLD.state='canceled' AND NEW.state<>'canceled' THEN
        RAISE EXCEPTION 'Canceled campaign is terminal' USING ERRCODE = '23514';
    END IF;
    IF NEW.state IN ('active','paused','closed') AND NOT EXISTS (
        SELECT 1 FROM campaign_scope cs WHERE (cs.tenant_id,cs.campaign_id)=(NEW.tenant_id,NEW.campaign_id)
    ) THEN
        RAISE EXCEPTION 'Active campaign requires a sealed scope' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER activate_sealed_campaign BEFORE INSERT OR UPDATE OF state ON campaign
    FOR EACH ROW EXECUTE FUNCTION require_campaign_scope();

DO $policies$
DECLARE n text;
BEGIN
    FOREACH n IN ARRAY ARRAY['repo_grant','bundle_approval','trusted_builder','build_attestation','campaign_scope','campaign_inventory_gap',
                             'publication_lane','workload_exclusion','projection_cursor','finalized_observation',
                             'fixed_milestone','evidence_snapshot','usage_entry'] LOOP
        EXECUTE format('ALTER TABLE graft.%I ENABLE ROW LEVEL SECURITY',n);
        EXECUTE format('ALTER TABLE graft.%I FORCE ROW LEVEL SECURITY',n);
        EXECUTE format('CREATE POLICY tenant_boundary ON graft.%I '
            'USING (tenant_id = NULLIF(current_setting(''graft.tenant_id'',true),'''')::uuid) '
            'WITH CHECK (tenant_id = NULLIF(current_setting(''graft.tenant_id'',true),'''')::uuid)',n);
    END LOOP;
END;
$policies$;

-- The API supplies the authenticated issuer/subject. This projection contains
-- only the campaign fields and totals available to target-only maintainers.
CREATE FUNCTION read_campaign_summaries(p_issuer text, p_subject text)
RETURNS TABLE (campaign_id uuid, state text, revision bigint, created_at timestamptz,
    preview_ready boolean, repositories bigint, workloads bigint, unmapped_repositories bigint,
    unmapped_workloads bigint)
LANGUAGE sql STABLE SET search_path = graft, pg_temp AS $$
    WITH permitted AS (
        SELECT repo_id FROM repo_grant g
        WHERE g.tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
          AND (g.issuer,g.subject)=(p_issuer,p_subject)
    )
    SELECT c.campaign_id,c.state,c.revision,c.created_at,c.preview_ready,
           visible.repositories,visible.workloads,visible.unmapped_repositories,visible.unmapped_workloads
    FROM campaign c
    CROSS JOIN LATERAL (
        SELECT count(*) AS repositories,
               COALESCE(sum(mapped.count),0)::bigint AS workloads,
               count(*) FILTER (WHERE mapped.count=0 AND gaps.count=0) AS unmapped_repositories,
               COALESCE(sum(gaps.count),0)::bigint AS unmapped_workloads
        FROM target t
        CROSS JOIN LATERAL (
            SELECT count(*) FROM target_workload w
            WHERE (w.tenant_id,w.campaign_id,w.repo_id)=(t.tenant_id,t.campaign_id,t.repo_id)
        ) mapped
        CROSS JOIN LATERAL (
            SELECT count(*) FROM campaign_inventory_gap g
            WHERE (g.tenant_id,g.campaign_id,g.repo_id)=(t.tenant_id,t.campaign_id,t.repo_id)
        ) gaps
        WHERE (t.tenant_id,t.campaign_id)=(c.tenant_id,c.campaign_id)
          AND t.repo_id IN (SELECT repo_id FROM permitted)
    ) visible
    WHERE c.tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
      AND (visible.repositories>0 OR c.seed_repo_id IN (SELECT repo_id FROM permitted))
$$;
REVOKE ALL ON FUNCTION read_campaign_summaries(text,text) FROM PUBLIC;

-- Common evidence check for both the latest serving state and historical replay.
CREATE FUNCTION verified_observation_result(
    p_tenant uuid, p_campaign uuid, p_repo bigint, p_module text, p_profile sha256_digest,
    p_evaluator sha256_digest, p_criteria sha256_digest, p_digests sha256_digest[]
) RETURNS text
LANGUAGE sql STABLE SET search_path = graft, pg_temp AS $$
    SELECT CASE
        WHEN NOT EXISTS (
            SELECT 1 FROM bundle_approval b WHERE b.tenant_id=p_tenant
                AND b.purpose='evaluator' AND b.bundle_digest=p_evaluator AND b.withdrawn_at IS NULL
        ) THEN 'unknown'
        WHEN count(*)=0 OR count(a.result) FILTER (WHERE a.result IN ('present','unaffected','absent')) <> count(*)
            THEN 'unknown'
        WHEN bool_and(a.result='unaffected') THEN 'unaffected'
        WHEN bool_and(a.result IN ('present','unaffected')) THEN 'fixed'
        WHEN bool_or(a.result IN ('present','unaffected')) THEN 'partial'
        ELSE 'unfixed'
    END
    FROM unnest(p_digests) AS digest(value)
    LEFT JOIN LATERAL (
        SELECT CASE WHEN trust.builder_id IS NULL THEN 'unknown' ELSE a.result END AS result
        FROM artifact_assessment a
        LEFT JOIN build_attestation proof ON (proof.tenant_id,proof.repo_id,proof.attestation_ref)
            = (a.tenant_id,a.repo_id,a.provenance_ref)
            AND proof.artifact_digest=a.artifact_digest AND proof.built_sha=a.built_sha
            AND proof.module_name=a.module_name AND proof.build_profile=a.build_profile
            AND proof.packaged_output_digest=a.packaged_output_digest
            AND proof.dependency_manifest=a.dependency_manifest
        LEFT JOIN trusted_builder trust ON (trust.tenant_id,trust.repo_id,trust.builder_id)
            = (proof.tenant_id,proof.repo_id,proof.builder_id) AND trust.revoked_at IS NULL
        WHERE a.tenant_id=p_tenant AND a.campaign_id=p_campaign AND a.repo_id=p_repo
            AND a.artifact_digest=digest.value AND a.module_name=p_module AND a.build_profile=p_profile
            AND a.evaluator_bundle=p_evaluator AND a.fix_criteria_digest=p_criteria
        ORDER BY a.assessed_at DESC, a.assessment_id DESC LIMIT 1
    ) a ON true
$$;

-- Retain the projection history as an audit record. Live regression and the
-- milestone cache trust only historical fixed receipts with still-valid proof.
CREATE FUNCTION trusted_fixed_history(
    p_tenant uuid, p_campaign uuid, p_repo bigint, p_workload uuid, p_module text,
    p_profile sha256_digest, p_evaluator sha256_digest, p_criteria sha256_digest
) RETURNS TABLE (generation bigint, revision bigint, observed_at timestamptz, evidence_ref text)
LANGUAGE sql STABLE SET search_path = graft, pg_temp AS $$
    SELECT f.generation,f.revision,f.observed_at,f.evidence_ref
    FROM finalized_observation f
    WHERE (f.tenant_id,f.campaign_id,f.repo_id,f.workload_id)=(p_tenant,p_campaign,p_repo,p_workload)
        AND verified_observation_result(p_tenant,p_campaign,p_repo,p_module,p_profile,
            p_evaluator,p_criteria,f.artifact_digests)='fixed'
$$;

CREATE FUNCTION has_trusted_prior_fix(
    p_tenant uuid, p_campaign uuid, p_repo bigint, p_workload uuid, p_module text,
    p_profile sha256_digest, p_evaluator sha256_digest, p_criteria sha256_digest,
    p_generation bigint, p_revision bigint
) RETURNS boolean
LANGUAGE sql STABLE SET search_path = graft, pg_temp AS $$
    SELECT EXISTS (
        SELECT 1 FROM finalized_observation f
        WHERE (f.tenant_id,f.campaign_id,f.repo_id,f.workload_id)=(p_tenant,p_campaign,p_repo,p_workload)
          AND (f.generation,f.revision)<(p_generation,p_revision)
          AND verified_observation_result(p_tenant,p_campaign,p_repo,p_module,p_profile,
              p_evaluator,p_criteria,f.artifact_digests)='fixed'
    )
$$;

-- Invoked after receipts or proof changes. The cursor serializes one workload
-- projection and records a high watermark. It never skips earlier open work.
CREATE FUNCTION project_workload_evidence(p_campaign uuid, p_repo bigint, p_workload uuid)
RETURNS void LANGUAGE plpgsql SET search_path = graft, pg_temp AS $$
DECLARE
    t uuid := NULLIF(current_setting('graft.tenant_id',true),'')::uuid;
    checked_at timestamptz := statement_timestamp();
    binding record;
    observation record;
    first_fixed record;
    outcome text;
BEGIN
    SELECT tw.frozen_module,tw.frozen_profile,sc.evaluator_bundle,sc.fix_criteria_digest
    INTO binding
    FROM target_workload tw
    JOIN campaign_scope sc USING (tenant_id,campaign_id)
    WHERE (tw.tenant_id,tw.campaign_id,tw.repo_id,tw.workload_id)=(t,p_campaign,p_repo,p_workload);
    IF NOT FOUND THEN RETURN; END IF;

    INSERT INTO projection_cursor (tenant_id,campaign_id,repo_id,workload_id)
        VALUES (t,p_campaign,p_repo,p_workload) ON CONFLICT DO NOTHING;
    PERFORM 1 FROM projection_cursor c
        WHERE (c.tenant_id,c.campaign_id,c.repo_id,c.workload_id)=(t,p_campaign,p_repo,p_workload) FOR UPDATE;

    FOR observation IN
        SELECT d.* FROM deployment_observation d
        WHERE d.tenant_id=t AND d.workload_id=p_workload
            AND d.observed_at <= checked_at+interval '2 minutes'
            AND NOT EXISTS (
                SELECT 1 FROM finalized_observation f
                WHERE (f.tenant_id,f.campaign_id,f.repo_id,f.workload_id,f.generation,f.revision)
                    = (t,p_campaign,p_repo,p_workload,d.generation,d.revision)
            )
        ORDER BY d.generation,d.revision
    LOOP
        outcome := verified_observation_result(t,p_campaign,p_repo,binding.frozen_module,binding.frozen_profile,
            binding.evaluator_bundle,binding.fix_criteria_digest,observation.artifact_digests);
        UPDATE projection_cursor c SET last_projected_generation=observation.generation,
            last_projected_revision=observation.revision
        WHERE (c.tenant_id,c.campaign_id,c.repo_id,c.workload_id)=(t,p_campaign,p_repo,p_workload)
            AND (c.last_projected_generation,c.last_projected_revision)<(observation.generation,observation.revision);
        INSERT INTO finalized_observation VALUES (t,p_campaign,p_repo,p_workload,
            observation.generation,observation.revision,outcome,observation.observed_at,
            observation.evidence_ref,observation.artifact_digests);
    END LOOP;
    SELECT h.* INTO first_fixed FROM trusted_fixed_history(t,p_campaign,p_repo,p_workload,
        binding.frozen_module,binding.frozen_profile,binding.evaluator_bundle,binding.fix_criteria_digest) h
    ORDER BY h.observed_at,h.generation,h.revision LIMIT 1;
    IF FOUND THEN
        INSERT INTO fixed_milestone VALUES (t,p_campaign,p_repo,p_workload,first_fixed.observed_at,
            first_fixed.generation,first_fixed.revision,first_fixed.evidence_ref)
        ON CONFLICT (tenant_id,campaign_id,repo_id,workload_id) DO UPDATE
        SET first_fixed_at=excluded.first_fixed_at,first_generation=excluded.first_generation,
            first_revision=excluded.first_revision,evidence_ref=excluded.evidence_ref;
    ELSE
        DELETE FROM fixed_milestone m WHERE (m.tenant_id,m.campaign_id,m.repo_id,m.workload_id)
            = (t,p_campaign,p_repo,p_workload);
    END IF;
END;
$$;

-- Current status always uses the latest revision of the current reporter.
-- A heartbeat can extend freshness only for the exact identified revision.
CREATE VIEW current_workload_evidence WITH (security_invoker = true) AS
WITH current_state AS (
    SELECT tw.tenant_id,tw.campaign_id,tw.repo_id,tw.workload_id,o.generation,o.revision,o.observed_at,
           o.artifact_digests AS active_artifact_digests,x.exclusion_id,x.expires_at AS exclusion_expires_at,
           CASE WHEN w.retired_at IS NULL THEN 'active' ELSE 'retired' END AS workload_state,
           GREATEST(o.observed_at,h.last_observed_at) AS last_observed_at,
           tw.frozen_module,tw.frozen_profile,sc.evaluator_bundle,sc.fix_criteria_digest,
           CASE
               WHEN o.revision IS NULL OR b.withdrawn_at IS NOT NULL OR
                   GREATEST(o.observed_at,h.last_observed_at)+w.max_evidence_age<=now() OR
                   GREATEST(o.observed_at,h.last_observed_at)>now()+interval '2 minutes' THEN 'unknown'
               ELSE verified_observation_result(tw.tenant_id,tw.campaign_id,tw.repo_id,tw.frozen_module,
                   tw.frozen_profile,sc.evaluator_bundle,sc.fix_criteria_digest,o.artifact_digests)
           END AS result
    FROM target_workload tw
    JOIN workload w USING (tenant_id,repo_id,workload_id)
    LEFT JOIN campaign_scope sc USING (tenant_id,campaign_id)
    LEFT JOIN bundle_approval b ON b.tenant_id=sc.tenant_id AND b.purpose='evaluator'
        AND b.bundle_digest=sc.evaluator_bundle
    LEFT JOIN LATERAL (
        SELECT generation,revision,observed_at,artifact_digests FROM deployment_observation d
        WHERE sc.scope_digest IS NOT NULL AND w.retired_at IS NULL AND d.tenant_id=tw.tenant_id
            AND d.workload_id=tw.workload_id AND d.generation=w.reporter_generation
        ORDER BY revision DESC LIMIT 1
    ) o ON true
    LEFT JOIN workload_heartbeat h ON (h.tenant_id,h.workload_id,h.generation,h.revision)
        = (tw.tenant_id,tw.workload_id,o.generation,o.revision)
    LEFT JOIN LATERAL (
        SELECT e.exclusion_id,e.expires_at FROM workload_exclusion e
        WHERE sc.scope_digest IS NOT NULL AND (e.tenant_id,e.campaign_id,e.repo_id,e.workload_id)
            = (tw.tenant_id,tw.campaign_id,tw.repo_id,tw.workload_id)
            AND e.created_at<=now() AND e.expires_at>now() AND e.revoked_at IS NULL
        ORDER BY e.created_at DESC,e.exclusion_id DESC LIMIT 1
    ) x ON true
), regression_state AS (
    SELECT c.*, CASE WHEN result IN ('partial','unfixed') THEN
        has_trusted_prior_fix(c.tenant_id,c.campaign_id,c.repo_id,c.workload_id,
            c.frozen_module,c.frozen_profile,c.evaluator_bundle,c.fix_criteria_digest,c.generation,c.revision)
        ELSE false END AS fixed_before
    FROM current_state c
)
SELECT tenant_id,campaign_id,repo_id,workload_id,generation,revision,observed_at,last_observed_at,
       active_artifact_digests,exclusion_id,exclusion_expires_at,workload_state,
       CASE WHEN exclusion_id IS NOT NULL THEN 'excluded'
           WHEN result='unaffected' THEN 'unaffected' ELSE 'in_scope' END AS disposition,
       CASE WHEN result='unfixed' THEN CASE WHEN fixed_before THEN 'regressed' ELSE 'pending' END
           ELSE result END AS status,
       COALESCE(fixed_before AND result IN ('partial','unfixed'),false) AS regression
FROM regression_state;
COMMIT;
