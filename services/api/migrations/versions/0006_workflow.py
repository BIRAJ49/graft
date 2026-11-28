"""Workflow command permissions, scoped dispatch and recorded assessment receipts."""
from alembic import op
revision="0006_workflow"
down_revision="0005_github_reconcile"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""
    GRANT INSERT ON graft.attempt TO graft_command;
    GRANT UPDATE(is_current,state,reason) ON graft.attempt TO graft_command;
    GRANT UPDATE(state,lease_token,lease_until,available_at,last_error_code) ON graft.work_item TO graft_command;
    GRANT SELECT ON graft.tenant TO graft_worker;
    GRANT EXECUTE ON FUNCTION graft.lock_preview_approval(text,graft.sha256_digest) TO graft_command;
    GRANT SELECT ON graft.tenant TO graft_approver;
    CREATE TABLE graft.fixture_assessment (
      tenant_id uuid NOT NULL, campaign_id uuid NOT NULL, repo_id bigint NOT NULL,
      attempt_no integer NOT NULL, manifest_digest graft.sha256_digest NOT NULL,
      recorded_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY(tenant_id,campaign_id,repo_id,attempt_no,manifest_digest),
      FOREIGN KEY(tenant_id,campaign_id,repo_id,attempt_no) REFERENCES graft.attempt
    );
    ALTER TABLE graft.fixture_assessment ENABLE ROW LEVEL SECURITY;
    ALTER TABLE graft.fixture_assessment FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_boundary ON graft.fixture_assessment
      USING (tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid)
      WITH CHECK (tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid);
    GRANT SELECT,INSERT ON graft.fixture_assessment TO graft_worker;
    GRANT SELECT ON graft.fixture_assessment TO graft_reader;
    CREATE INDEX workflow_dispatch ON graft.work_item(tenant_id,priority DESC,deadline_at,available_at)
      WHERE kind='verify_attempt' AND job_class='bulk_verify' AND state IN ('queued','leased');
    """)
