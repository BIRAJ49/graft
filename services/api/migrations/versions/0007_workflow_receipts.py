"""Persist accepted protocol receipts; restrict workflow command queue updates."""
from alembic import op
revision="0007_workflow_receipts"
down_revision="0006_workflow"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""
    CREATE POLICY command_workflow_updates ON graft.work_item AS RESTRICTIVE FOR UPDATE TO graft_command
        USING (kind IN ('preview','verify_attempt') AND job_class IN ('interactive_preview','bulk_verify'))
        WITH CHECK (kind IN ('preview','verify_attempt') AND job_class IN ('interactive_preview','bulk_verify'));
    CREATE TABLE graft.fixture_workflow_receipt (
      tenant_id uuid NOT NULL, campaign_id uuid NOT NULL, repo_id bigint NOT NULL, attempt_no integer NOT NULL,
      job_id uuid NOT NULL, manifest_digest graft.sha256_digest NOT NULL,
      recorded_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY(tenant_id,campaign_id,repo_id,attempt_no),
      FOREIGN KEY(tenant_id,campaign_id,repo_id,attempt_no) REFERENCES graft.attempt
    );
    ALTER TABLE graft.fixture_workflow_receipt ENABLE ROW LEVEL SECURITY;
    ALTER TABLE graft.fixture_workflow_receipt FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_boundary ON graft.fixture_workflow_receipt
      USING (tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid)
      WITH CHECK (tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid);
    GRANT SELECT,INSERT ON graft.fixture_workflow_receipt TO graft_worker;
    GRANT SELECT ON graft.fixture_workflow_receipt TO graft_reader;
    """)
