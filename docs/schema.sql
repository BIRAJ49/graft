-- Graft core PostgreSQL schema. Apply once to an empty database/schema as the
-- migration owner. UUIDs are assigned by the application. The runtime roles,
-- their grants, and the authenticated tenant resolver are deployment concerns.
BEGIN;
CREATE SCHEMA graft;
-- Routing, deletion and pre-installation receipts are administered by
-- dedicated control-plane roles. Tenant runtime roles have no access here.
CREATE SCHEMA graft_internal;
REVOKE ALL ON SCHEMA graft_internal FROM PUBLIC;
SET LOCAL search_path TO graft, public;

CREATE DOMAIN git_sha AS text CHECK (VALUE ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
CREATE DOMAIN sha256_digest AS text CHECK (VALUE ~ '^sha256:[0-9a-f]{64}$');

-- All elements are validated ASCII strings. Sorted compact JSON is therefore
-- exactly the RFC 8785 serialization of the bare array.
CREATE FUNCTION canonical_active_set_digest(digests sha256_digest[]) RETURNS sha256_digest
LANGUAGE sql IMMUTABLE STRICT SET search_path = graft, pg_temp AS $$
    SELECT CASE WHEN count(*)=count(DISTINCT digest) THEN
        ('sha256:'||encode(sha256(convert_to('['||COALESCE(
            string_agg(to_json(digest)::text, ',' ORDER BY digest COLLATE "C"), '')||']','UTF8')),'hex'))::sha256_digest
    END
    FROM unnest(digests) AS item(digest)
$$;

CREATE TABLE tenant (
    tenant_id uuid PRIMARY KEY,
    name text NOT NULL,
    policy jsonb NOT NULL DEFAULT '{}',
    revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0),
    policy_digest sha256_digest NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE membership (
    tenant_id uuid NOT NULL REFERENCES tenant,
    issuer text NOT NULL,
    subject text NOT NULL,
    role text NOT NULL CHECK (role IN ('admin', 'campaign_owner', 'maintainer', 'viewer')),
    PRIMARY KEY (tenant_id, issuer, subject)
);

CREATE TABLE installation (
    tenant_id uuid NOT NULL REFERENCES tenant,
    installation_id bigint NOT NULL UNIQUE,
    account_id bigint NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY (tenant_id, installation_id)
);

CREATE TABLE repository (
    tenant_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    installation_id bigint NOT NULL,
    full_name text NOT NULL,
    owner_team text NOT NULL,
    default_branch text NOT NULL DEFAULT 'main',
    default_build_profile sha256_digest,
    enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY (tenant_id, repo_id),
    FOREIGN KEY (tenant_id, installation_id) REFERENCES installation
);

CREATE TABLE package_policy (
    tenant_id uuid NOT NULL REFERENCES tenant,
    policy_digest sha256_digest NOT NULL,
    manifest_ref text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, policy_digest)
);

CREATE TABLE build_profile (
    tenant_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    profile_digest sha256_digest NOT NULL,
    manifest_ref text NOT NULL,
    package_policy_digest sha256_digest NOT NULL,
    PRIMARY KEY (tenant_id, repo_id, profile_digest),
    FOREIGN KEY (tenant_id, repo_id) REFERENCES repository,
    FOREIGN KEY (tenant_id, package_policy_digest) REFERENCES package_policy
);

CREATE TABLE build_profile_module (
    tenant_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    profile_digest sha256_digest NOT NULL,
    module_name text NOT NULL,
    PRIMARY KEY (tenant_id, repo_id, profile_digest, module_name),
    FOREIGN KEY (tenant_id, repo_id, profile_digest) REFERENCES build_profile
);

ALTER TABLE repository ADD CONSTRAINT repository_default_profile
    FOREIGN KEY (tenant_id, repo_id, default_build_profile) REFERENCES build_profile;

CREATE TABLE workload (
    tenant_id uuid NOT NULL,
    workload_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    service_name text NOT NULL,
    environment text NOT NULL,
    reporter_identity text NOT NULL,
    reporter_issuer text NOT NULL,
    reporter_generation bigint NOT NULL DEFAULT 1 CHECK (reporter_generation BETWEEN 1 AND 9007199254740991),
    max_evidence_age interval NOT NULL CHECK (max_evidence_age > interval '0'),
    build_module text NOT NULL,
    build_profile_digest sha256_digest NOT NULL,
    config_revision bigint NOT NULL DEFAULT 1 CHECK (config_revision BETWEEN 1 AND 9007199254740991),
    retired_at timestamptz,
    retirement_reason text,
    PRIMARY KEY (tenant_id, workload_id),
    UNIQUE (tenant_id, repo_id, workload_id),
    FOREIGN KEY (tenant_id, repo_id, build_profile_digest, build_module) REFERENCES build_profile_module,
    CHECK ((retired_at IS NULL) = (retirement_reason IS NULL))
);
CREATE UNIQUE INDEX workload_one_active_binding ON workload (tenant_id,repo_id,service_name,environment)
    WHERE retired_at IS NULL;

CREATE FUNCTION guard_workload_binding() RETURNS trigger
LANGUAGE plpgsql SET search_path = graft, pg_temp AS $$
BEGIN
    IF OLD.retired_at IS NOT NULL OR
        (OLD.tenant_id,OLD.workload_id,OLD.repo_id,OLD.service_name,OLD.environment,OLD.build_module,OLD.build_profile_digest)
        IS DISTINCT FROM
        (NEW.tenant_id,NEW.workload_id,NEW.repo_id,NEW.service_name,NEW.environment,NEW.build_module,NEW.build_profile_digest)
    THEN
        RAISE EXCEPTION 'Workload binding is immutable and retirement is terminal' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER immutable_workload_binding BEFORE UPDATE ON workload
    FOR EACH ROW EXECUTE FUNCTION guard_workload_binding();

CREATE TABLE campaign (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    seed_repo_id bigint NOT NULL,
    seed_pr_number bigint NOT NULL CHECK (seed_pr_number > 0),
    seed_before git_sha,
    seed_after git_sha,
    seed_selection jsonb NOT NULL,
    predecessor_id uuid,
    preview_digest sha256_digest,
    preview_manifest_ref text,
    preview_evaluator_bundle sha256_digest,
    preview_ready boolean GENERATED ALWAYS AS (preview_digest IS NOT NULL) STORED,
    preview_summary jsonb,
    library_coordinate text NOT NULL,
    target_version text NOT NULL,
    policy_snapshot jsonb NOT NULL,
    policy_digest sha256_digest NOT NULL,
    selected_engine_kind text NOT NULL CHECK (selected_engine_kind IN ('rule_baseline','ranker')),
    selected_engine_bundle sha256_digest NOT NULL,
    selected_shadow_ranker_bundle sha256_digest,
    fix_criteria jsonb,
    fix_criteria_digest sha256_digest,
    state text NOT NULL CHECK (state IN ('draft', 'active', 'paused', 'closed', 'canceled')),
    revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0),
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, campaign_id),
    FOREIGN KEY (tenant_id, seed_repo_id) REFERENCES repository,
    FOREIGN KEY (tenant_id, predecessor_id) REFERENCES campaign,
    CHECK (predecessor_id IS DISTINCT FROM campaign_id),
    CHECK ((seed_before IS NULL) = (seed_after IS NULL)),
    CHECK (state IN ('draft', 'canceled') OR (seed_before IS NOT NULL AND seed_after IS NOT NULL)),
    CHECK ((preview_digest IS NULL) = (preview_summary IS NULL)),
    CHECK ((preview_digest IS NULL) = (preview_manifest_ref IS NULL)),
    CHECK ((preview_digest IS NULL) = (preview_evaluator_bundle IS NULL)),
    CHECK ((fix_criteria IS NULL) = (fix_criteria_digest IS NULL)),
    CHECK (preview_digest IS NULL OR (seed_before IS NOT NULL AND fix_criteria IS NOT NULL))
);

CREATE TABLE target (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    branch text NOT NULL,
    build_profile sha256_digest NOT NULL,
    required_checks jsonb NOT NULL,
    decision text NOT NULL DEFAULT 'pending'
        CHECK (decision IN ('pending', 'applicable', 'already_fixed', 'unaffected', 'needs_review')),
    indexed_sha git_sha,
    index_manifest sha256_digest,
    decision_evidence jsonb NOT NULL DEFAULT '{"version":1,"summary":"Preview pending","sites":[],"artifacts":{}}',
    PRIMARY KEY (tenant_id, campaign_id, repo_id),
    FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaign,
    FOREIGN KEY (tenant_id, repo_id, build_profile) REFERENCES build_profile
);

CREATE TABLE target_workload (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    workload_id uuid NOT NULL,
    frozen_module text NOT NULL,
    frozen_profile sha256_digest NOT NULL,
    PRIMARY KEY (tenant_id, campaign_id, repo_id, workload_id),
    FOREIGN KEY (tenant_id, campaign_id, repo_id) REFERENCES target,
    FOREIGN KEY (tenant_id, repo_id, workload_id) REFERENCES workload (tenant_id, repo_id, workload_id),
    FOREIGN KEY (tenant_id, repo_id, frozen_profile, frozen_module) REFERENCES build_profile_module
);

CREATE TABLE attempt (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    attempt_no integer NOT NULL CHECK (attempt_no > 0),
    is_current boolean NOT NULL DEFAULT true,
    base_sha git_sha NOT NULL,
    engine_kind text NOT NULL CHECK (engine_kind IN ('ranker', 'rule_baseline')),
    engine_bundle sha256_digest NOT NULL,
    policy_digest sha256_digest NOT NULL,
    tool_digest sha256_digest NOT NULL,
    input_manifest sha256_digest NOT NULL,
    edit_plan sha256_digest,
    validation_manifest sha256_digest,
    scope_complete boolean,
    state text NOT NULL CHECK (state IN ('planned', 'verifying', 'ready',
        'failed', 'superseded', 'declined', 'deferred', 'needs_review')),
    reason text,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, campaign_id, repo_id, attempt_no),
    FOREIGN KEY (tenant_id, campaign_id, repo_id) REFERENCES target,
    CHECK (state <> 'ready' OR (edit_plan IS NOT NULL AND validation_manifest IS NOT NULL AND scope_complete IS NOT NULL))
);
CREATE UNIQUE INDEX attempt_one_current ON attempt (tenant_id, campaign_id, repo_id)
    WHERE is_current;

CREATE TABLE attempt_artifact (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    attempt_no integer NOT NULL,
    kind text NOT NULL CHECK (kind IN ('diff','validation','plan','seed_index','target_index',
        'base_comparison','failure_report')),
    digest sha256_digest NOT NULL,
    object_ref text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, campaign_id, repo_id, attempt_no, kind, digest),
    FOREIGN KEY (tenant_id, campaign_id, repo_id, attempt_no) REFERENCES attempt
);

CREATE FUNCTION guard_attempt_inputs() RETURNS trigger
LANGUAGE plpgsql SET search_path = graft, pg_temp AS $$
BEGIN
    IF (OLD.tenant_id,OLD.campaign_id,OLD.repo_id,OLD.attempt_no,OLD.base_sha,OLD.engine_kind,
        OLD.engine_bundle,OLD.policy_digest,OLD.tool_digest,OLD.input_manifest,OLD.created_at)
       IS DISTINCT FROM
       (NEW.tenant_id,NEW.campaign_id,NEW.repo_id,NEW.attempt_no,NEW.base_sha,NEW.engine_kind,
        NEW.engine_bundle,NEW.policy_digest,NEW.tool_digest,NEW.input_manifest,NEW.created_at)
       OR (OLD.edit_plan IS NOT NULL AND OLD.edit_plan IS DISTINCT FROM NEW.edit_plan)
       OR (OLD.validation_manifest IS NOT NULL AND
           (OLD.validation_manifest,OLD.scope_complete) IS DISTINCT FROM (NEW.validation_manifest,NEW.scope_complete)) THEN
        RAISE EXCEPTION 'Attempt inputs and recorded outputs are immutable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER immutable_attempt BEFORE UPDATE ON attempt
    FOR EACH ROW EXECUTE FUNCTION guard_attempt_inputs();

CREATE TABLE pull_request (
    tenant_id uuid NOT NULL,
    pr_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    attempt_no integer NOT NULL,
    publication_branch text NOT NULL,
    pr_number bigint CHECK (pr_number > 0),
    state text NOT NULL CHECK (state IN ('publishing', 'abandoned', 'open', 'closed', 'merged')),
    published_sha git_sha NOT NULL,
    current_head_sha git_sha,
    merge_sha git_sha,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, pr_id),
    UNIQUE (tenant_id, repo_id, pr_number),
    UNIQUE (tenant_id, campaign_id, repo_id, attempt_no, pr_id),
    FOREIGN KEY (tenant_id, campaign_id, repo_id, attempt_no) REFERENCES attempt,
    CHECK (
        (state IN ('publishing', 'abandoned') AND pr_number IS NULL AND current_head_sha IS NULL)
        OR (state IN ('open', 'closed', 'merged') AND pr_number IS NOT NULL AND current_head_sha IS NOT NULL)
    ),
    CHECK ((state = 'merged') = (merge_sha IS NOT NULL))
);
CREATE UNIQUE INDEX active_publication_branch ON pull_request (tenant_id, repo_id, publication_branch)
    WHERE state IN ('publishing', 'open');
CREATE UNIQUE INDEX active_target_pr ON pull_request (tenant_id, campaign_id, repo_id)
    WHERE state IN ('publishing', 'open');

CREATE FUNCTION guard_publication_identity() RETURNS trigger
LANGUAGE plpgsql SET search_path = graft, pg_temp AS $$
BEGIN
    IF (OLD.tenant_id,OLD.pr_id,OLD.campaign_id,OLD.repo_id,OLD.attempt_no,OLD.publication_branch,
        OLD.published_sha,OLD.created_at) IS DISTINCT FROM
       (NEW.tenant_id,NEW.pr_id,NEW.campaign_id,NEW.repo_id,NEW.attempt_no,NEW.publication_branch,
        NEW.published_sha,NEW.created_at)
       OR (OLD.pr_number IS NOT NULL AND OLD.pr_number IS DISTINCT FROM NEW.pr_number)
       OR (OLD.merge_sha IS NOT NULL AND OLD.merge_sha IS DISTINCT FROM NEW.merge_sha)
       OR (OLD.state IN ('abandoned','merged') AND OLD.state<>NEW.state)
       OR (OLD.state<>'publishing' AND OLD.state<>NEW.state AND NEW.state IN ('publishing','abandoned')) THEN
        RAISE EXCEPTION 'Publication identity or transition is invalid' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER immutable_publication BEFORE UPDATE ON pull_request
    FOR EACH ROW EXECUTE FUNCTION guard_publication_identity();

CREATE TABLE pr_head_verification (
    tenant_id uuid NOT NULL,
    pr_id uuid NOT NULL,
    head_sha git_sha NOT NULL,
    checked_sha git_sha NOT NULL,
    check_context text NOT NULL CHECK (check_context IN ('head', 'merge_group', 'merge_result')),
    validation_manifest sha256_digest NOT NULL,
    result text NOT NULL CHECK (result IN ('passed', 'failed', 'unresolved')),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, pr_id, head_sha, checked_sha, check_context, validation_manifest),
    FOREIGN KEY (tenant_id, pr_id) REFERENCES pull_request,
    CHECK (check_context <> 'head' OR head_sha = checked_sha)
);

CREATE TABLE review_decision (
    tenant_id uuid NOT NULL,
    decision_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    attempt_no integer NOT NULL,
    reviewer text NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('accept', 'edit', 'reject', 'defer')),
    reason text NOT NULL,
    evidence jsonb NOT NULL,
    pr_id uuid,
    expected_head_sha git_sha,
    verified_sha git_sha,
    verification_context text,
    verification_manifest sha256_digest,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, decision_id),
    FOREIGN KEY (tenant_id, campaign_id, repo_id) REFERENCES target,
    FOREIGN KEY (tenant_id, campaign_id, repo_id, attempt_no) REFERENCES attempt,
    FOREIGN KEY (tenant_id, campaign_id, repo_id, attempt_no, pr_id)
        REFERENCES pull_request (tenant_id, campaign_id, repo_id, attempt_no, pr_id),
    FOREIGN KEY (tenant_id, pr_id, expected_head_sha, verified_sha, verification_context, verification_manifest)
        REFERENCES pr_head_verification,
    CHECK ((pr_id IS NULL) = (expected_head_sha IS NULL)),
    CHECK (num_nonnulls(verified_sha, verification_context, verification_manifest) IN (0,3)),
    CHECK (verification_manifest IS NULL OR pr_id IS NOT NULL),
    CHECK (outcome <> 'accept' OR verification_manifest IS NOT NULL)
);

CREATE FUNCTION verify_review_head() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = graft, pg_temp AS $$
BEGIN
    IF NEW.tenant_id IS DISTINCT FROM NULLIF(current_setting('graft.tenant_id',true),'')::uuid THEN
        RAISE EXCEPTION 'Review tenant context does not match' USING ERRCODE = '23514';
    END IF;
    IF NEW.pr_id IS NOT NULL THEN
        PERFORM 1 FROM pull_request p
        WHERE (p.tenant_id,p.campaign_id,p.repo_id,p.attempt_no,p.pr_id)
              = (NEW.tenant_id,NEW.campaign_id,NEW.repo_id,NEW.attempt_no,NEW.pr_id)
          AND p.state='open' AND p.current_head_sha=NEW.expected_head_sha
        FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Review requires the current open pull request head' USING ERRCODE = '23514';
        END IF;
    ELSIF EXISTS (
        SELECT 1 FROM pull_request p
        WHERE (p.tenant_id,p.campaign_id,p.repo_id,p.attempt_no)
              = (NEW.tenant_id,NEW.campaign_id,NEW.repo_id,NEW.attempt_no)
          AND p.state IN ('publishing','open')
    ) THEN
        RAISE EXCEPTION 'Published attempts require a pull request head' USING ERRCODE = '23514';
    END IF;
    IF NEW.outcome='accept' AND NOT EXISTS (
        SELECT 1 FROM pr_head_verification v
        WHERE (v.tenant_id,v.pr_id,v.head_sha,v.checked_sha,v.check_context,v.validation_manifest)
              = (NEW.tenant_id,NEW.pr_id,NEW.expected_head_sha,NEW.verified_sha,
                 NEW.verification_context,NEW.verification_manifest)
          AND v.result='passed'
    ) THEN
        RAISE EXCEPTION 'Acceptance requires passing verification' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER review_current_head BEFORE INSERT ON review_decision
    FOR EACH ROW EXECUTE FUNCTION verify_review_head();

-- Each observation is a complete snapshot of the active artifact digests.
-- The ingestion service also validates digest format, identity, completeness,
-- freshness and signature before writing. An empty set yields unknown coverage.
CREATE TABLE deployment_observation (
    tenant_id uuid NOT NULL,
    workload_id uuid NOT NULL,
    generation bigint NOT NULL CHECK (generation BETWEEN 1 AND 9007199254740991),
    revision bigint NOT NULL CHECK (revision BETWEEN 1 AND 9007199254740991),
    observed_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    artifact_digests sha256_digest[] NOT NULL,
    -- The ingestion canonicalizes the sorted unique digest array per RFC 8785.
    active_set_digest sha256_digest NOT NULL,
    body_digest sha256_digest NOT NULL,
    evidence_ref text NOT NULL,
    observability text NOT NULL DEFAULT 'complete' CHECK (observability IN ('complete','unknown')),
    PRIMARY KEY (tenant_id, workload_id, generation, revision),
    FOREIGN KEY (tenant_id, workload_id) REFERENCES workload,
    CHECK (cardinality(artifact_digests) <= 256),
    CHECK (observability='complete' OR cardinality(artifact_digests)=0),
    CHECK (active_set_digest IS NOT DISTINCT FROM canonical_active_set_digest(artifact_digests))
) PARTITION BY HASH (tenant_id, workload_id);
CREATE TABLE deployment_observation_p0 PARTITION OF deployment_observation FOR VALUES WITH (MODULUS 4, REMAINDER 0);
CREATE TABLE deployment_observation_p1 PARTITION OF deployment_observation FOR VALUES WITH (MODULUS 4, REMAINDER 1);
CREATE TABLE deployment_observation_p2 PARTITION OF deployment_observation FOR VALUES WITH (MODULUS 4, REMAINDER 2);
CREATE TABLE deployment_observation_p3 PARTITION OF deployment_observation FOR VALUES WITH (MODULUS 4, REMAINDER 3);
CREATE INDEX observation_retention ON deployment_observation (received_at);
CREATE INDEX observation_freshness ON deployment_observation (tenant_id, workload_id, observed_at);

CREATE FUNCTION require_active_reporter() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = graft, pg_temp AS $$
BEGIN
    PERFORM 1 FROM workload w
    WHERE (w.tenant_id,w.workload_id,w.reporter_generation)=(NEW.tenant_id,NEW.workload_id,NEW.generation)
      AND w.tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
      AND w.retired_at IS NULL FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Observation requires the current active reporter' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER observation_active_reporter BEFORE INSERT ON deployment_observation
    FOR EACH ROW EXECUTE FUNCTION require_active_reporter();

CREATE TABLE workload_heartbeat (
    tenant_id uuid NOT NULL,
    workload_id uuid NOT NULL,
    generation bigint NOT NULL,
    revision bigint NOT NULL,
    active_set_digest sha256_digest NOT NULL,
    last_observed_at timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, workload_id, generation, revision),
    FOREIGN KEY (tenant_id, workload_id, generation, revision) REFERENCES deployment_observation
);

CREATE FUNCTION validate_heartbeat() RETURNS trigger
LANGUAGE plpgsql SET search_path = graft, pg_temp AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND
        ((NEW.tenant_id,NEW.workload_id,NEW.generation,NEW.revision,NEW.active_set_digest)
         IS DISTINCT FROM (OLD.tenant_id,OLD.workload_id,OLD.generation,OLD.revision,OLD.active_set_digest)
         OR NEW.last_observed_at < OLD.last_observed_at) THEN
        RAISE EXCEPTION 'Heartbeat identity and timestamp must be monotonic' USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM deployment_observation d
        JOIN workload w USING (tenant_id,workload_id)
        WHERE (d.tenant_id,d.workload_id,d.generation,d.revision)
            = (NEW.tenant_id,NEW.workload_id,NEW.generation,NEW.revision)
            AND d.generation=w.reporter_generation
            AND w.retired_at IS NULL
            AND d.observability='complete'
            AND d.active_set_digest=NEW.active_set_digest
            AND NEW.last_observed_at>=d.observed_at
            AND NOT EXISTS (
                SELECT 1 FROM deployment_observation newer WHERE newer.tenant_id=d.tenant_id
                    AND newer.workload_id=d.workload_id AND newer.generation=d.generation
                    AND newer.revision>d.revision
            )
    ) THEN
        RAISE EXCEPTION 'Heartbeat requires the current active set' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER enforce_heartbeat BEFORE INSERT OR UPDATE ON workload_heartbeat
    FOR EACH ROW EXECUTE FUNCTION validate_heartbeat();

CREATE TABLE artifact_assessment (
    tenant_id uuid NOT NULL,
    campaign_id uuid NOT NULL,
    repo_id bigint NOT NULL,
    artifact_digest sha256_digest NOT NULL,
    build_profile sha256_digest NOT NULL,
    module_name text NOT NULL,
    assessment_id uuid NOT NULL,
    built_sha git_sha,
    evaluator_bundle sha256_digest NOT NULL,
    fix_criteria_digest sha256_digest NOT NULL,
    result text NOT NULL CHECK (result IN ('present', 'unaffected', 'absent', 'unknown')),
    provenance_ref text,
    packaged_output_digest sha256_digest,
    dependency_manifest sha256_digest,
    evidence_ref text NOT NULL,
    assessed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, assessment_id),
    FOREIGN KEY (tenant_id, campaign_id, repo_id) REFERENCES target,
    FOREIGN KEY (tenant_id, repo_id, build_profile, module_name) REFERENCES build_profile_module,
    CHECK (result = 'unknown' OR num_nonnulls(built_sha,provenance_ref,packaged_output_digest,dependency_manifest)=4)
);
CREATE INDEX assessment_lookup ON artifact_assessment
    (tenant_id, campaign_id, repo_id, artifact_digest, build_profile, module_name, assessed_at DESC);

CREATE TABLE inbound_event (
    tenant_id uuid NOT NULL REFERENCES tenant,
    source text NOT NULL,
    delivery_id text NOT NULL,
    payload_digest sha256_digest NOT NULL,
    payload_ref text NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, source, delivery_id)
);
CREATE INDEX inbound_event_retention ON inbound_event (received_at);

CREATE TABLE command_receipt (
    tenant_id uuid NOT NULL REFERENCES tenant,
    actor text NOT NULL,
    idempotency_key text NOT NULL,
    request_digest sha256_digest NOT NULL,
    method text NOT NULL,
    route text NOT NULL,
    status_code integer NOT NULL CHECK (status_code BETWEEN 200 AND 599),
    response jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, actor, idempotency_key)
);
CREATE INDEX command_receipt_retention ON command_receipt (recorded_at);

CREATE TABLE work_item (
    tenant_id uuid NOT NULL REFERENCES tenant,
    job_id uuid NOT NULL,
    operation_key text NOT NULL,
    kind text NOT NULL,
    job_class text NOT NULL DEFAULT 'interactive_preview'
        CHECK (job_class IN ('evidence','interactive_preview','bulk_verify','publication','export')),
    priority integer NOT NULL DEFAULT 0,
    deadline_at timestamptz,
    payload jsonb NOT NULL,
    state text NOT NULL CHECK (state IN ('queued', 'leased', 'done', 'dead', 'canceled')),
    available_at timestamptz NOT NULL DEFAULT now(),
    lease_token uuid,
    lease_until timestamptz,
    tries integer NOT NULL DEFAULT 0 CHECK (tries >= 0),
    last_error_code text,
    PRIMARY KEY (tenant_id, job_id),
    UNIQUE (tenant_id, operation_key),
    CHECK ((state = 'leased') = (lease_token IS NOT NULL)),
    CHECK ((state = 'leased') = (lease_until IS NOT NULL))
);
CREATE INDEX claim_jobs ON work_item (tenant_id, job_class, priority DESC, available_at) WHERE state = 'queued';
CREATE INDEX recover_leases ON work_item (tenant_id, lease_until) WHERE state = 'leased';

CREATE TABLE audit_event (
    tenant_id uuid NOT NULL REFERENCES tenant,
    event_id uuid NOT NULL,
    actor text NOT NULL,
    action text NOT NULL,
    resource jsonb NOT NULL,
    evidence_ref text,
    occurred_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, event_id)
);

CREATE TABLE graft_internal.inbound_quarantine (
    delivery_id text PRIMARY KEY,
    installation_id bigint NOT NULL,
    payload_digest sha256_digest NOT NULL,
    payload_ref text NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX inbound_quarantine_retention ON graft_internal.inbound_quarantine (received_at);

-- Trusted middleware binds graft.tenant_id using transaction-local set_config
-- after authentication. Missing scope yields no visible rows. Never grant a
-- runtime role table ownership, superuser, BYPASSRLS or arbitrary SQL access.
DO $policies$
DECLARE
    table_name text;
BEGIN
    FOR table_name IN
        SELECT tablename FROM pg_tables WHERE schemaname = 'graft'
    LOOP
        EXECUTE format('ALTER TABLE graft.%I ENABLE ROW LEVEL SECURITY', table_name);
        EXECUTE format('ALTER TABLE graft.%I FORCE ROW LEVEL SECURITY', table_name);
        EXECUTE format(
            'CREATE POLICY tenant_boundary ON graft.%I '
            'USING (tenant_id = NULLIF(current_setting(''graft.tenant_id'', true), '''')::uuid) '
            'WITH CHECK (tenant_id = NULLIF(current_setting(''graft.tenant_id'', true), '''')::uuid)',
            table_name
        );
    END LOOP;
END;
$policies$;
COMMIT;
