"""Authorize cell access and fence offboarding in the independent directory."""

from alembic import op

revision = "0002_directory_controls"
down_revision = "0001_directory"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        DO $$ DECLARE role_name text; BEGIN
            FOREACH role_name IN ARRAY ARRAY['graft_directory_guard','graft_directory_operator'] LOOP
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
                    EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOBYPASSRLS',role_name);
                END IF;
            END LOOP;
        END $$;
        ALTER TABLE graft_directory.deletion_tombstone ADD COLUMN request_id uuid;

        CREATE FUNCTION graft_directory.lock_active_cell(p_tenant uuid,p_cell text,p_epoch bigint)
        RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=graft_directory,pg_catalog,pg_temp AS $$
        DECLARE route cell_epoch%ROWTYPE;
        BEGIN
            SELECT * INTO route FROM cell_epoch WHERE tenant_id=p_tenant FOR SHARE;
            IF NOT FOUND OR route.cell_id<>p_cell OR (p_epoch IS NOT NULL AND route.writer_epoch<>p_epoch)
              OR EXISTS (SELECT 1 FROM deletion_tombstone WHERE tenant_id=p_tenant) THEN
                RETURN NULL;
            END IF;
            RETURN route.writer_epoch;
        END $$;

        CREATE FUNCTION graft_directory.fence_for_offboarding(p_tenant uuid,p_cell text,p_request uuid,p_days integer)
        RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=graft_directory,pg_catalog,pg_temp AS $$
        DECLARE route cell_epoch%ROWTYPE; prior deletion_tombstone%ROWTYPE;
        BEGIN
            SELECT * INTO route FROM cell_epoch WHERE tenant_id=p_tenant FOR UPDATE;
            IF NOT FOUND OR route.cell_id<>p_cell OR p_request IS NULL OR p_days NOT BETWEEN 1 AND 365 THEN
                RETURN NULL;
            END IF;
            SELECT * INTO prior FROM deletion_tombstone WHERE tenant_id=p_tenant;
            IF FOUND THEN
                RETURN CASE WHEN prior.request_id=p_request THEN route.writer_epoch ELSE NULL END;
            END IF;
            INSERT INTO deletion_tombstone(tenant_id,request_id,requested_at,backups_expire_at)
            VALUES (p_tenant,p_request,statement_timestamp(),statement_timestamp()+make_interval(days=>p_days));
            UPDATE cell_epoch SET writer_epoch=writer_epoch+1,changed_at=statement_timestamp()
            WHERE tenant_id=p_tenant RETURNING writer_epoch INTO route.writer_epoch;
            RETURN route.writer_epoch;
        END $$;

        CREATE FUNCTION graft_directory.promote_cell(p_tenant uuid,p_old text,p_epoch bigint,p_new text)
        RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=graft_directory,pg_catalog,pg_temp AS $$
        DECLARE route cell_epoch%ROWTYPE;
        BEGIN
            SELECT * INTO route FROM cell_epoch WHERE tenant_id=p_tenant FOR UPDATE;
            IF NOT FOUND OR route.cell_id<>p_old OR route.writer_epoch<>p_epoch
              OR p_new IS NULL OR char_length(p_new) NOT BETWEEN 1 AND 128 OR p_new=p_old
              OR EXISTS (SELECT 1 FROM deletion_tombstone WHERE tenant_id=p_tenant) THEN
                RETURN NULL;
            END IF;
            UPDATE cell_epoch SET cell_id=p_new,writer_epoch=writer_epoch+1,changed_at=statement_timestamp()
            WHERE tenant_id=p_tenant RETURNING writer_epoch INTO route.writer_epoch;
            RETURN route.writer_epoch;
        END $$;

        REVOKE ALL ON FUNCTION graft_directory.lock_active_cell(uuid,text,bigint),
            graft_directory.fence_for_offboarding(uuid,text,uuid,integer),
            graft_directory.promote_cell(uuid,text,bigint,text) FROM PUBLIC;
        GRANT USAGE ON SCHEMA graft_directory TO graft_directory_guard,graft_directory_operator;
        GRANT EXECUTE ON FUNCTION graft_directory.lock_active_cell(uuid,text,bigint) TO graft_directory_guard;
        GRANT EXECUTE ON FUNCTION graft_directory.fence_for_offboarding(uuid,text,uuid,integer),
            graft_directory.promote_cell(uuid,text,bigint,text) TO graft_directory_operator;
    """)
