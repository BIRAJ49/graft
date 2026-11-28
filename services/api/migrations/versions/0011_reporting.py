"""Fence signed workload reports against the registered reporter generation."""

from alembic import op

revision = "0011_reporting"
down_revision = "0010_observed_pr_checks"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION graft.lock_reporter_workload(p_workload uuid, p_generation bigint,
            p_issuer text, p_subject text) RETURNS interval
        LANGUAGE sql SECURITY DEFINER SET search_path=graft,pg_catalog,pg_temp AS $$
            SELECT w.max_evidence_age FROM workload w
            JOIN repository r USING (tenant_id,repo_id)
            JOIN installation i USING (tenant_id,installation_id)
            WHERE w.tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
              AND w.workload_id=p_workload AND w.reporter_generation=p_generation
              AND w.reporter_issuer=p_issuer AND w.reporter_identity=p_subject
              AND w.retired_at IS NULL AND r.enabled AND i.enabled
            FOR UPDATE OF w
            FOR SHARE OF r,i
        $$;
        REVOKE ALL ON FUNCTION graft.lock_reporter_workload(uuid,bigint,text,text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION graft.lock_reporter_workload(uuid,bigint,text,text) TO graft_reporter;
    """)
