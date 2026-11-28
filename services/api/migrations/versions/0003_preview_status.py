"""Expose a bounded preview state and lock bundle trust during publication."""

from alembic import op

revision = "0003_preview_status"
down_revision = "0002_registry"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE INDEX preview_job_by_revision ON graft.work_item (
            tenant_id, (payload->>'campaign_id'), (payload->>'revision'), available_at DESC, job_id
        ) WHERE kind='preview' AND job_class='interactive_preview'
    """)
    op.execute("""
        CREATE FUNCTION graft.read_preview_job_state(p_campaign uuid, p_revision bigint) RETURNS text
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = graft, pg_temp AS $$
            SELECT COALESCE((
                SELECT CASE WHEN state='dead' THEN 'failed'
                            WHEN state='leased' AND lease_until>statement_timestamp() THEN 'running'
                            ELSE 'queued' END
                FROM work_item
                WHERE tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
                  AND kind='preview' AND job_class='interactive_preview'
                  AND payload->>'campaign_id'=p_campaign::text AND payload->>'revision'=p_revision::text
                ORDER BY available_at DESC, job_id LIMIT 1
            ), 'queued')
        $$;
    """)
    op.execute(
        "REVOKE ALL ON FUNCTION graft.read_preview_job_state(uuid,bigint) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION graft.read_preview_job_state(uuid,bigint) TO graft_reader"
    )

    op.execute("""
        CREATE FUNCTION graft.lock_preview_approval(p_purpose text, p_bundle graft.sha256_digest) RETURNS boolean
        LANGUAGE sql SECURITY DEFINER SET search_path = graft, pg_temp AS $$
            SELECT COALESCE((
                SELECT true FROM bundle_approval
                WHERE tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
                  AND purpose=p_purpose AND bundle_digest=p_bundle AND withdrawn_at IS NULL
                FOR SHARE
            ), false)
        $$;
    """)
    op.execute(
        "REVOKE ALL ON FUNCTION graft.lock_preview_approval(text,graft.sha256_digest) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION graft.lock_preview_approval(text,graft.sha256_digest) TO graft_worker"
    )
