"""Persist one auditable offboarding request per tenant."""

from alembic import op

revision = "0014_offboarding"
down_revision = "0013_evidence_exports"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='graft_offboarder') THEN
                CREATE ROLE graft_offboarder NOLOGIN NOSUPERUSER NOBYPASSRLS;
            END IF;
        END $$;
        CREATE TABLE graft.offboarding_request (
            tenant_id uuid PRIMARY KEY REFERENCES graft.tenant,
            request_id uuid NOT NULL,
            requested_by text NOT NULL,
            reason text NOT NULL,
            requested_at timestamptz NOT NULL DEFAULT now(),
            directory_epoch bigint CHECK (directory_epoch>0),
            fenced_at timestamptz,
            CHECK ((directory_epoch IS NULL)=(fenced_at IS NULL))
        );
        ALTER TABLE graft.offboarding_request ENABLE ROW LEVEL SECURITY;
        ALTER TABLE graft.offboarding_request FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_boundary ON graft.offboarding_request
            USING (tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid)
            WITH CHECK (tenant_id=NULLIF(current_setting('graft.tenant_id',true),'')::uuid);
        GRANT USAGE ON SCHEMA graft TO graft_offboarder;
        GRANT SELECT,INSERT ON graft.offboarding_request TO graft_command;
        GRANT SELECT ON graft.offboarding_request TO graft_offboarder;
        GRANT UPDATE (directory_epoch,fenced_at) ON graft.offboarding_request TO graft_offboarder;
    """)
