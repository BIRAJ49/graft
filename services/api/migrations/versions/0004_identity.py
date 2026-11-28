"""Server-side browser sessions, one-use flows and integration routing."""
from alembic import op
revision="0004_identity"
down_revision="0003_preview_status"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""
    CREATE TABLE graft_internal.browser_session (
      sid text PRIMARY KEY, issuer text NOT NULL, subject text NOT NULL,
      tenant_id uuid, csrf text NOT NULL, generation bigint NOT NULL DEFAULT 1,
      authenticated_at bigint NOT NULL, expires_at bigint NOT NULL, mode text NOT NULL
    );
    CREATE TABLE graft_internal.browser_flow (
      state text PRIMARY KEY, kind text NOT NULL, binding text NOT NULL,
      data jsonb NOT NULL, expires_at bigint NOT NULL
    );
    CREATE TABLE graft_internal.installation_route (
      installation_id bigint PRIMARY KEY, tenant_id uuid NOT NULL, account_id bigint NOT NULL
    );
    ALTER TABLE graft_internal.inbound_quarantine ADD COLUMN event_name text;
    ALTER TABLE graft_internal.inbound_quarantine ADD COLUMN raw_body bytea;
    ALTER TABLE graft_internal.inbound_quarantine ADD COLUMN promoted_at timestamptz;
    GRANT USAGE ON SCHEMA graft_internal TO graft_command,graft_ingress;
    GRANT SELECT,INSERT,UPDATE,DELETE ON graft_internal.browser_session,graft_internal.browser_flow TO graft_command;
    GRANT SELECT,INSERT ON graft_internal.installation_route TO graft_command;
    GRANT SELECT ON graft_internal.installation_route TO graft_quarantine,graft_ingress;
    GRANT UPDATE (promoted_at) ON graft_internal.inbound_quarantine TO graft_quarantine;
    GRANT DELETE ON graft_internal.inbound_quarantine TO graft_quarantine;
    GRANT SELECT ON graft.installation,graft.repository TO graft_ingress;
    GRANT UPDATE (enabled) ON graft.installation,graft.repository TO graft_ingress;
    """)
