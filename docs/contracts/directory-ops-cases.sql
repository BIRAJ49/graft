-- Run against a migrated disposable directory as its migration owner.
BEGIN;
INSERT INTO graft_directory.cell_epoch(tenant_id,cell_id,writer_epoch)
VALUES ('26000000-0000-4000-8000-000000000001','fixture-primary',1);
SET LOCAL ROLE graft_directory_guard;
DO $$
BEGIN
    IF graft_directory.lock_active_cell('26000000-0000-4000-8000-000000000001','fixture-primary',1) IS DISTINCT FROM 1::bigint THEN
        RAISE EXCEPTION 'Active directory writer is unavailable';
    END IF;
END $$;
RESET ROLE;
SET LOCAL ROLE graft_directory_operator;
DO $$
BEGIN
    IF graft_directory.promote_cell('26000000-0000-4000-8000-000000000001','fixture-primary',1,'fixture-recovery') IS DISTINCT FROM 2::bigint THEN
        RAISE EXCEPTION 'Recovery routing did not advance the writer epoch';
    END IF;
    IF graft_directory.promote_cell('26000000-0000-4000-8000-000000000001','fixture-primary',1,'fixture-recovery') IS NOT NULL THEN
        RAISE EXCEPTION 'A stale writer was able to promote';
    END IF;
END $$;
RESET ROLE;
SET LOCAL ROLE graft_directory_guard;
DO $$
BEGIN
    IF graft_directory.lock_active_cell('26000000-0000-4000-8000-000000000001','fixture-primary',1) IS NOT NULL
        OR graft_directory.lock_active_cell('26000000-0000-4000-8000-000000000001','fixture-recovery',2) IS DISTINCT FROM 2::bigint THEN
        RAISE EXCEPTION 'Promotion did not fence the previous writer';
    END IF;
END $$;
RESET ROLE;
SET LOCAL ROLE graft_directory_operator;
DO $$
DECLARE
    t uuid := '26000000-0000-4000-8000-000000000001';
    request_id uuid := '26000000-0000-4000-8000-000000000002';
    first_epoch bigint;
BEGIN
    first_epoch := graft_directory.fence_for_offboarding(t,'fixture-recovery',request_id,35);
    IF first_epoch IS DISTINCT FROM 3::bigint
        OR graft_directory.fence_for_offboarding(t,'fixture-recovery',request_id,35) IS DISTINCT FROM first_epoch
        OR graft_directory.fence_for_offboarding(t,'fixture-recovery',gen_random_uuid(),35) IS NOT NULL
        OR graft_directory.promote_cell(t,'fixture-recovery',3,'fixture-primary') IS NOT NULL THEN
        RAISE EXCEPTION 'Offboarding did not establish an immutable and idempotent fence';
    END IF;
END $$;
RESET ROLE;
SET LOCAL ROLE graft_directory_guard;
DO $$
BEGIN
    IF graft_directory.lock_active_cell('26000000-0000-4000-8000-000000000001','fixture-recovery',NULL) IS NOT NULL THEN
        RAISE EXCEPTION 'Offboarded tenant retained directory access';
    END IF;
END $$;
ROLLBACK;
