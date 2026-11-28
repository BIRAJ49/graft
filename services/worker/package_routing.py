"""Pure policy routing for the package broker; no credentials enter build guests."""
from urllib.parse import urlsplit
from services.worker.replay import validate_manifest

def resolve_route(policy, group, *, private_required=False):
    validate_manifest(policy,"package-policy")
    mirrors={m["mirror_id"]:m for m in policy["mirrors"]}
    if len(mirrors)!=len(policy["mirrors"]):raise ValueError("Duplicate mirror")
    for m in mirrors.values():
        u=urlsplit(m["endpoint"])
        if u.scheme!="https" or not u.hostname or u.username or u.password or u.query or u.fragment:
            raise ValueError("Invalid mirror endpoint")
    routes=policy["routes"]
    if len({r["group_prefix"] for r in routes})!=len(routes):raise ValueError("Duplicate route")
    for r in routes:
        if r["mirror_id"] not in mirrors or mirrors[r["mirror_id"]]["access"]!=r["required_access"]:
            raise ValueError("Invalid route access")
    matches=[r for r in routes if group==r["group_prefix"] or group.startswith(r["group_prefix"]+".")]
    if matches:
        route=max(matches,key=lambda r:len(r["group_prefix"]))
        mirror=mirrors[route["mirror_id"]]
    else:
        mirror=mirrors.get(policy.get("default_public_mirror"))
        if not mirror or mirror["access"]!="public":raise ValueError("No authorized route")
    if private_required and mirror["access"]!="private":raise ValueError("Private route unavailable")
    return dict(mirror)
