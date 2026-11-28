BEGIN;
DO $directory$
DECLARE
    tenant uuid := gen_random_uuid();
BEGIN
    IF to_regnamespace('graft') IS NOT NULL THEN
        RAISE EXCEPTION 'Directory and cell schemas share a database';
    END IF;
    INSERT INTO graft_directory.cell_epoch (tenant_id,cell_id,writer_epoch) VALUES (tenant,'cell-a',1);
    UPDATE graft_directory.cell_epoch SET writer_epoch=2,cell_id='cell-b' WHERE tenant_id=tenant;
    BEGIN
        UPDATE graft_directory.cell_epoch SET writer_epoch=1,cell_id='cell-a' WHERE tenant_id=tenant;
        RAISE EXCEPTION 'Accepted a stale writer epoch';
    EXCEPTION WHEN check_violation THEN NULL; END;
    INSERT INTO graft_directory.deletion_tombstone (tenant_id,requested_at,backups_expire_at)
        VALUES (tenant,now(),now()+interval '35 days');
    IF NOT EXISTS (
        SELECT 1 FROM graft_directory.deletion_tombstone d JOIN graft_directory.cell_epoch e USING (tenant_id)
        WHERE d.tenant_id=tenant AND e.writer_epoch=2 AND e.cell_id='cell-b'
    ) THEN RAISE EXCEPTION 'Directory lost its epoch or offboarding record'; END IF;
END;
$directory$;
ROLLBACK;
