"""Route signed provider events to the publication reconciler."""
from alembic import op
revision="0009_publication_events"
down_revision="0008_publication"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""
    DROP POLICY ingress_github_insert ON graft.work_item;
    CREATE POLICY ingress_github_insert ON graft.work_item AS RESTRICTIVE FOR INSERT TO graft_ingress
        WITH CHECK ((kind='github_reconcile' AND job_class='evidence') OR
                    (kind='github_pr_reconcile' AND job_class='publication'));
    -- Lock inventory rows while admitting a recorded write. Revocation waits
    -- for this small local transaction; the provider independently fences it.
    CREATE FUNCTION graft.lock_publication_repository(p_repo bigint) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=graft,pg_catalog,pg_temp AS $$
    DECLARE available boolean;
    BEGIN
      SELECT r.enabled AND i.enabled INTO available FROM repository r
      JOIN installation i USING(tenant_id,installation_id)
      WHERE r.tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid AND r.repo_id=p_repo
      FOR SHARE OF r,i;
      RETURN COALESCE(available,false);
    END $$;
    REVOKE ALL ON FUNCTION graft.lock_publication_repository(bigint) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION graft.lock_publication_repository(bigint) TO graft_publisher;
    """)
