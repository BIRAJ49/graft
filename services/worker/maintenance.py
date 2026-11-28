"""Report a tenant's cell health or prune already-archived serving history."""

import argparse
from datetime import UTC, datetime, timedelta
import json
import os
from types import SimpleNamespace
from uuid import UUID

from services.api.database import execute
from services.api.directory import worker_directory
from services.api.reporting import EvidenceDatabase


def metrics(db, tenant):
    with db.transaction(SimpleNamespace(tenant_id=tenant)) as conn:
        return execute(conn, "SELECT cell_metrics()").scalar_one()


def retain(db, tenant, workload, days, limit):
    cutoff = datetime.now(UTC) - timedelta(days=days)
    with db.transaction(SimpleNamespace(tenant_id=tenant)) as conn:
        return execute(conn, """
            SELECT prune_observation_history(:workload,:before,:limit)
        """, workload=workload, before=cutoff, limit=limit).scalar_one()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", type=UUID, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("metrics")
    retention = commands.add_parser("retain")
    retention.add_argument("--workload", required=True, type=UUID)
    retention.add_argument("--days", type=int, required=True, choices=range(1, 366), metavar="1..365")
    retention.add_argument("--limit", type=int, default=100, choices=range(1, 1001), metavar="1..1000")
    args = parser.parse_args()
    if args.command == "metrics":
        db = EvidenceDatabase("graft_monitor", os.environ["GRAFT_MONITOR_DATABASE_URL"], worker_directory())
        operation = lambda: metrics(db, args.tenant)
    else:
        db = EvidenceDatabase("graft_retention", os.environ["GRAFT_RETENTION_DATABASE_URL"], worker_directory())
        operation = lambda: {"deleted_observations": retain(db, args.tenant, args.workload, args.days, args.limit)}
    try:
        print(json.dumps(operation(), sort_keys=True))
    finally:
        db.close()


if __name__ == "__main__":
    main()
