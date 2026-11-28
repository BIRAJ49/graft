"""Project check identities from the reconciled recorded-provider revision."""

from alembic import op

revision = "0010_observed_pr_checks"
down_revision = "0009_publication_events"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE graft.fixture_pr_observation ADD COLUMN checks jsonb
            CHECK (jsonb_typeof(checks) = 'array' AND jsonb_array_length(checks) <= 3);
        CREATE FUNCTION graft.guard_pr_observation_checks() RETURNS trigger
        LANGUAGE plpgsql SET search_path=graft,pg_catalog,pg_temp AS $$
        BEGIN
            IF OLD.checks IS NOT NULL OR NEW.checks IS NULL THEN
                RAISE EXCEPTION 'Recorded PR checks are immutable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER immutable_pr_observation_checks
            BEFORE UPDATE OF checks ON graft.fixture_pr_observation
            FOR EACH ROW EXECUTE FUNCTION graft.guard_pr_observation_checks();
        GRANT UPDATE (checks) ON graft.fixture_pr_observation TO graft_publisher;
    """)
