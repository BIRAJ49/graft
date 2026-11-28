-- Apply to the routing directory database, independently of cell databases and restores.
BEGIN;
CREATE SCHEMA graft_directory;
REVOKE ALL ON SCHEMA graft_directory FROM PUBLIC;

CREATE TABLE graft_directory.cell_epoch (
    tenant_id uuid PRIMARY KEY,
    cell_id text NOT NULL,
    writer_epoch bigint NOT NULL CHECK (writer_epoch > 0),
    changed_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE graft_directory.deletion_tombstone (
    tenant_id uuid PRIMARY KEY,
    requested_at timestamptz NOT NULL,
    purged_at timestamptz,
    backups_expire_at timestamptz NOT NULL CHECK (backups_expire_at > requested_at)
);

CREATE FUNCTION graft_directory.advance_writer_epoch() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR NEW.writer_epoch<=OLD.writer_epoch THEN
        RAISE EXCEPTION 'Writer epoch must strictly increase' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER require_new_writer_epoch BEFORE UPDATE ON graft_directory.cell_epoch
    FOR EACH ROW EXECUTE FUNCTION graft_directory.advance_writer_epoch();
COMMIT;
