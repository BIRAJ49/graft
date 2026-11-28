"""Expose bounded maintenance operations without giving operators table ownership."""

from alembic import op

revision = "0015_cell_maintenance"
down_revision = "0014_offboarding"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION graft.prune_observation_history(p_workload uuid,p_before timestamptz,p_limit integer)
        RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=graft,pg_catalog,pg_temp AS $$
        DECLARE tenant uuid := NULLIF(current_setting('graft.tenant_id',true),'')::uuid; removed integer;
        BEGIN
            PERFORM 1 FROM workload w WHERE (w.tenant_id,w.workload_id)=(tenant,p_workload) FOR UPDATE;
            IF NOT FOUND THEN RETURN 0; END IF;

            WITH victims AS MATERIALIZED (
                SELECT o.tenant_id,o.workload_id,o.generation,o.revision FROM deployment_observation o
                JOIN workload w USING (tenant_id,workload_id)
                WHERE (o.tenant_id,o.workload_id)=(tenant,p_workload) AND o.received_at<p_before
                  AND NOT EXISTS (
                    SELECT 1 FROM workload_heartbeat h
                    WHERE (h.tenant_id,h.workload_id,h.generation,h.revision)=(o.tenant_id,o.workload_id,o.generation,o.revision)
                      AND h.last_observed_at>=p_before
                  )
                  AND (w.retired_at IS NOT NULL OR w.reporter_generation<>o.generation
                       OR EXISTS (SELECT 1 FROM deployment_observation newer
                           WHERE (newer.tenant_id,newer.workload_id,newer.generation)=(o.tenant_id,o.workload_id,o.generation)
                             AND newer.revision>o.revision))
                  AND NOT EXISTS (
                      SELECT 1 FROM target_workload mapping JOIN campaign_scope USING (tenant_id,campaign_id)
                      WHERE (mapping.tenant_id,mapping.workload_id)=(o.tenant_id,o.workload_id)
                        AND NOT EXISTS (
                            SELECT 1 FROM finalized_observation saved
                            WHERE (saved.tenant_id,saved.campaign_id,saved.repo_id,saved.workload_id,saved.generation,saved.revision)
                                =(mapping.tenant_id,mapping.campaign_id,mapping.repo_id,o.workload_id,o.generation,o.revision)
                        )
                  )
                ORDER BY o.received_at,o.generation,o.revision LIMIT LEAST(GREATEST(p_limit,0),1000)
            ), heartbeats AS (
                DELETE FROM workload_heartbeat h USING victims v
                WHERE (h.tenant_id,h.workload_id,h.generation,h.revision)=(v.tenant_id,v.workload_id,v.generation,v.revision)
            )
            DELETE FROM deployment_observation o USING victims v
            WHERE (o.tenant_id,o.workload_id,o.generation,o.revision)=(v.tenant_id,v.workload_id,v.generation,v.revision);
            GET DIAGNOSTICS removed = ROW_COUNT;
            RETURN removed;
        END $$;
        REVOKE ALL ON FUNCTION graft.prune_observation_history(uuid,timestamptz,integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION graft.prune_observation_history(uuid,timestamptz,integer) TO graft_retention;
        REVOKE DELETE ON graft.workload_heartbeat,graft.deployment_observation FROM graft_retention;

        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='graft_monitor') THEN
                CREATE ROLE graft_monitor NOLOGIN NOSUPERUSER NOBYPASSRLS;
            END IF;
        END $$;
        GRANT USAGE ON SCHEMA graft TO graft_monitor;
        CREATE FUNCTION graft.cell_metrics() RETURNS jsonb
        LANGUAGE sql SECURITY DEFINER STABLE SET search_path=graft,pg_catalog,pg_temp AS $$
            SELECT jsonb_build_object(
                'jobs',coalesce((SELECT jsonb_agg(to_jsonb(grouped) ORDER BY job_class,state)
                    FROM (SELECT job_class,state,count(*) AS count,
                              max(extract(epoch FROM now()-available_at)) FILTER (WHERE available_at<=now()) AS oldest_available_seconds
                          FROM work_item
                          WHERE tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
                            AND state IN ('queued','leased','dead')
                          GROUP BY job_class,state) grouped),'[]'::jsonb),
                'expired_leases',(SELECT count(*) FROM work_item
                    WHERE tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
                      AND state='leased' AND lease_until<=now()),
                'unsigned_snapshots',(SELECT count(*) FROM evidence_snapshot
                    WHERE tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid AND signed_at IS NULL),
                'unknown_workloads',(SELECT count(*) FROM current_workload_evidence
                    WHERE tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
                      AND status='unknown' AND disposition='in_scope')
            )
        $$;
        REVOKE ALL ON FUNCTION graft.cell_metrics() FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION graft.cell_metrics() TO graft_monitor;
    """)
