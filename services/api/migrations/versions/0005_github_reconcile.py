"""Restrict ingress reconciliation to GitHub jobs and inventory metadata."""
from alembic import op
revision="0005_github_reconcile"
down_revision="0004_identity"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""
    GRANT SELECT ON graft.work_item TO graft_ingress;
    GRANT UPDATE(state,lease_token,lease_until,tries,available_at,last_error_code) ON graft.work_item TO graft_ingress;
    CREATE POLICY ingress_github_read ON graft.work_item AS RESTRICTIVE FOR SELECT TO graft_ingress
        USING (kind='github_reconcile' AND job_class='evidence');
    CREATE POLICY ingress_github_update ON graft.work_item AS RESTRICTIVE FOR UPDATE TO graft_ingress
        USING (kind='github_reconcile' AND job_class='evidence')
        WITH CHECK (kind='github_reconcile' AND job_class='evidence');
    CREATE POLICY ingress_github_insert ON graft.work_item AS RESTRICTIVE FOR INSERT TO graft_ingress
        WITH CHECK (kind='github_reconcile' AND job_class='evidence');
    GRANT INSERT ON graft.repository TO graft_ingress;
    GRANT UPDATE(full_name,default_branch) ON graft.repository TO graft_ingress;
    """)
