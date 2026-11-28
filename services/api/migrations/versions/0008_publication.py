"""Recorded publication receipts and narrowly scoped publisher privileges."""
from alembic import op
revision="0008_publication"
down_revision="0007_workflow_receipts"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""
    GRANT EXECUTE ON FUNCTION graft.lock_preview_approval(text,graft.sha256_digest) TO graft_publisher;
    GRANT UPDATE(state,reason,is_current) ON graft.attempt TO graft_publisher;
    GRANT INSERT ON graft.attempt TO graft_publisher;
    CREATE FUNCTION graft.lock_publication_tenant() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=graft,pg_catalog,pg_temp AS $$
    BEGIN
      PERFORM 1 FROM tenant WHERE tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid FOR UPDATE;
      IF NOT FOUND THEN RAISE EXCEPTION 'Tenant unavailable'; END IF;
    END $$;
    REVOKE ALL ON FUNCTION graft.lock_publication_tenant() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION graft.lock_publication_tenant() TO graft_publisher;
    CREATE TABLE graft.fixture_publication_intent (
      tenant_id uuid NOT NULL, pr_id uuid NOT NULL, manifest_digest graft.sha256_digest NOT NULL,
      writer_epoch bigint NOT NULL CHECK(writer_epoch>0), blocked_reason text,
      PRIMARY KEY(tenant_id,pr_id), FOREIGN KEY(tenant_id,pr_id) REFERENCES graft.pull_request
    );
    CREATE TABLE graft.fixture_pr_observation (
      tenant_id uuid NOT NULL, pr_id uuid NOT NULL, provider_revision bigint NOT NULL,
      manifest_digest graft.sha256_digest NOT NULL, recorded_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY(tenant_id,pr_id,provider_revision), FOREIGN KEY(tenant_id,pr_id) REFERENCES graft.pull_request
    );
    CREATE TABLE graft.fixture_correction (
      tenant_id uuid NOT NULL, decision_id uuid NOT NULL, manifest_digest graft.sha256_digest NOT NULL,
      PRIMARY KEY(tenant_id,decision_id), FOREIGN KEY(tenant_id,decision_id) REFERENCES graft.review_decision
    );
    DO $$ DECLARE t text; BEGIN
      FOREACH t IN ARRAY ARRAY['fixture_publication_intent','fixture_pr_observation','fixture_correction'] LOOP
        EXECUTE format('ALTER TABLE graft.%I ENABLE ROW LEVEL SECURITY',t);
        EXECUTE format('ALTER TABLE graft.%I FORCE ROW LEVEL SECURITY',t);
        EXECUTE format('CREATE POLICY tenant_boundary ON graft.%I USING (tenant_id=NULLIF(current_setting(''graft.tenant_id'',true),'''')::uuid) WITH CHECK (tenant_id=NULLIF(current_setting(''graft.tenant_id'',true),'''')::uuid)',t);
        EXECUTE format('GRANT SELECT ON graft.%I TO graft_reader',t);
      END LOOP;
    END $$;
    GRANT INSERT ON graft.fixture_publication_intent,graft.fixture_pr_observation TO graft_publisher;
    GRANT UPDATE(blocked_reason) ON graft.fixture_publication_intent TO graft_publisher;
    GRANT INSERT ON graft.fixture_correction TO graft_command;
    """)
