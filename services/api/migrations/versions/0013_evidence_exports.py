"""Allow the projector to reopen a closed campaign when trust or coverage changes."""

from alembic import op

revision = "0013_evidence_exports"
down_revision = "0012_build_attestation"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION graft.reopen_unresolved_campaigns(p_limit integer) RETURNS integer
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=graft,pg_catalog,pg_temp AS $$
        DECLARE
            t uuid := NULLIF(current_setting('graft.tenant_id',true),'')::uuid;
            changed integer;
        BEGIN
            WITH invalid AS (
                SELECT c.tenant_id,c.campaign_id FROM campaign c
                WHERE c.tenant_id=t AND c.state='closed' AND EXISTS (
                    SELECT 1 FROM current_workload_evidence e
                    WHERE (e.tenant_id,e.campaign_id)=(c.tenant_id,c.campaign_id)
                      AND e.disposition<>'excluded' AND e.status NOT IN ('fixed','unaffected')
                )
                ORDER BY c.campaign_id LIMIT LEAST(GREATEST(p_limit,0),1000)
                FOR UPDATE OF c SKIP LOCKED
            ), reopened AS (
                UPDATE campaign c SET state='active',revision=c.revision+1 FROM invalid v
                WHERE (c.tenant_id,c.campaign_id)=(v.tenant_id,v.campaign_id)
                RETURNING c.campaign_id
            )
            INSERT INTO audit_event(tenant_id,event_id,actor,action,resource)
            SELECT t,gen_random_uuid(),'coverage-projector','campaign.reopened',
                jsonb_build_object('campaign_id',campaign_id,'reason','coverage_unresolved') FROM reopened;
            GET DIAGNOSTICS changed = ROW_COUNT;
            RETURN changed;
        END $$;
        REVOKE ALL ON FUNCTION graft.reopen_unresolved_campaigns(integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION graft.reopen_unresolved_campaigns(integer) TO graft_projector;
    """)
