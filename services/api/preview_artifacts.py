"""Development evidence downloads bound to the exact authorized preview."""

import json

from domain.artifacts import object_name, read_blob
from domain.commands import Problem, not_found
from services.api import campaigns
from services.api.database import execute


def resolve(conn, principal, id, repo, kind, preview):
    campaigns.visible_summary(conn, principal, id)
    row = campaigns._campaign(conn, id)
    if not principal.has_access(repo) or not principal.has_access(row["seed_repo_id"]):
        raise not_found()
    if row["preview_digest"] != preview or not row["preview_ready"]:
        raise Problem(409, "stale_preview", "Refresh the current preview.")
    target = execute(
        conn,
        "SELECT decision_evidence FROM target WHERE campaign_id=:id AND repo_id=:repo",
        id=id,
        repo=repo,
    ).scalar_one_or_none()
    if not target:
        raise not_found()
    key = target["artifacts"].get(kind)
    if not key:
        raise not_found()
    return key


def read_content(config, key):
    if config.environment != "development" or not config.preview_evidence_directory:
        raise Problem(
            503, "artifact_unavailable", "The preview evidence store is unavailable."
        )
    try:
        object_name(key)
    except ValueError:
        raise not_found() from None
    try:
        data = read_blob(config.preview_evidence_directory, key)
        json.loads(data)
    except (OSError, ValueError) as error:
        raise Problem(
            503,
            "artifact_unavailable",
            "The preview artifact is missing or failed integrity verification.",
        ) from error
    return data
