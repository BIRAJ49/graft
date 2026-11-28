"""Assign immutable builder key bindings and a dedicated attestation inbox role."""

from alembic import op

revision = "0012_build_attestation"
down_revision = "0011_reporting"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='graft_attester') THEN
                CREATE ROLE graft_attester NOLOGIN NOSUPERUSER NOBYPASSRLS;
            END IF;
        END $$;
        ALTER TABLE graft.trusted_builder ADD COLUMN signing_keys text[] NOT NULL DEFAULT ARRAY[]::text[]
            CHECK (cardinality(signing_keys)<=16);
        CREATE UNIQUE INDEX trusted_builder_identity ON graft.trusted_builder(tenant_id,builder_id);
        ALTER TABLE graft.build_attestation ADD COLUMN build_tree_sha graft.git_sha;
        ALTER TABLE graft.build_attestation ADD COLUMN envelope jsonb;
        CREATE FUNCTION graft.lock_attestation_builder(p_builder uuid,p_repo bigint)
        RETURNS SETOF graft.trusted_builder
        LANGUAGE sql SECURITY DEFINER SET search_path=graft,pg_catalog,pg_temp AS $$
            SELECT b.* FROM trusted_builder b
            JOIN repository r USING(tenant_id,repo_id)
            JOIN installation i USING(tenant_id,installation_id)
            WHERE b.tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid
              AND b.builder_id=p_builder AND b.repo_id=p_repo AND b.revoked_at IS NULL
              AND r.enabled AND i.enabled
            FOR SHARE OF b,r,i
        $$;
        REVOKE ALL ON FUNCTION graft.lock_attestation_builder(uuid,bigint) FROM PUBLIC;
        GRANT USAGE ON SCHEMA graft TO graft_attester;
        GRANT EXECUTE ON FUNCTION graft.lock_attestation_builder(uuid,bigint) TO graft_attester;
        GRANT INSERT,SELECT ON graft.build_attestation TO graft_attester;
        GRANT SELECT ON graft.build_profile_module TO graft_attester;
        GRANT INSERT ON graft.work_item TO graft_attester;
        CREATE POLICY attester_evidence_jobs ON graft.work_item AS RESTRICTIVE FOR INSERT TO graft_attester
            WITH CHECK (job_class='evidence' AND kind='assess_build');
    """)
