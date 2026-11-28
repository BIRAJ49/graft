"""Authorized source-read interface for Week 5; only returns pinned data, never executes it."""
from adapters import github
from domain.commands import Problem, not_found
from services.api.database import repository


def source_record(conn, principal, repo_id):
    if not principal.has_access(repo_id):
        raise not_found()
    row = repository(conn, repo_id)
    if not row["available"]:
        raise Problem(409, "repository_disabled", "The repository is disabled.")
    return row


def read_seed(conn, principal, config, repo_id, pr):
    row = source_record(conn, principal, repo_id)
    try:
        return github.seed(config, row, pr)
    except Problem:
        raise
    except Exception:
        raise Problem(503, "provider_unavailable", "Pinned seed lookup failed.") from None


def read_snapshot(conn, principal, config, repo_id, revision):
    row = source_record(conn, principal, repo_id)
    try:
        return github.snapshot(config, row, revision)
    except Problem:
        raise
    except Exception:
        raise Problem(503, "provider_unavailable", "Pinned source lookup failed.") from None
