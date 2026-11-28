"""Read-only GitHub broker: no credentials or publication authority exposed to workers."""
import base64
import hashlib
import json
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives import hashes
from adapters.oidc import b64,http_json
from domain.commands import Problem,digest,not_found

GIT_SHA = re.compile(r"[a-f0-9]{40}")


def git_sha(value):
    if not isinstance(value, str) or not GIT_SHA.fullmatch(value):
        raise ValueError("Invalid Git object identity")
    return value


def sha(value): return "sha256:"+hashlib.sha256(value).hexdigest()

def recorded_installation(i):
    records={101:(101,"graft-demo",[(101,"billing"),(102,"orders"),(103,"search"),(104,"reporting"),(105,"archive")]),
             201:(201,"graft-other",[(201,"private")]),
             301:(101,"graft-demo",[(301,"connected")]),
             401:(201,"graft-other",[(401,"connected")])}
    if i not in records: raise not_found()
    account,org,repos=records[i]
    return {"installation_id":i,"account_id":account,"repositories":[{"repo_id":r,"full_name":org+"/"+name,"default_branch":"main"} for r,name in repos]}

def app_jwt(config):
    key=serialization.load_pem_private_key(config.github_private_key.get_secret_value().encode(),password=None)
    t=int(time.time()); a=b64(b'{"alg":"RS256","typ":"JWT"}'); b=b64(json.dumps({"iat":t-30,"exp":t+540,"iss":str(config.github_app_id)}).encode())
    return a+"."+b+"."+b64(key.sign((a+"."+b).encode(),padding.PKCS1v15(),hashes.SHA256()))

def api(path,token,data=None):
    if not path.startswith("/") or path.startswith("//"): raise ValueError("Invalid API path")
    return http_json("https://api.github.com"+path,data=json.dumps(data).encode() if data is not None else None,
      headers={"Authorization":"Bearer "+token,"Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28","Content-Type":"application/json","User-Agent":"Graft-read-broker"})

def token(config,installation,repo=None):
    body={"permissions":{"contents":"read","metadata":"read","pull_requests":"read"}}
    if repo is not None: body["repository_ids"]=[repo]
    return api(f"/app/installations/{installation}/access_tokens",app_jwt(config),body)["token"]

def installation(config,i):
    if config.github_mode=="recorded": return recorded_installation(i)
    if config.github_mode!="live": raise Problem(503,"provider_unavailable","GitHub is not configured.")
    info=api(f"/app/installations/{i}",app_jwt(config))
    if info["id"]!=i or info["app_id"]!=config.github_app_id or info.get("suspended_at") or info.get("target_type")!="Organization":
        raise not_found()
    access = token(config, i)
    account = info["account"]["id"]
    repositories = {}
    expected_total = None
    for page in range(1,101):
        result = api(f"/installation/repositories?per_page=100&page={page}", access)
        total = result["total_count"]
        batch = result["repositories"]
        if type(total) is not int or not 0 <= total <= 10_000:
            raise ValueError("Invalid repository inventory size")
        if expected_total is None:
            expected_total = total
        if total != expected_total or len(batch) > 100 or len(repositories) + len(batch) > total:
            raise ValueError("Inventory changed during pagination")
        for repo in batch:
            repo_id = repo["id"]
            if type(repo_id) is not int or not 0 < repo_id <= 9_007_199_254_740_991:
                raise ValueError("Invalid repository identity")
            if repo["owner"]["id"] != account or repo_id in repositories:
                raise ValueError("Repository inventory identity mismatch")
            repositories[repo_id] = {
                "repo_id": repo_id,
                "full_name": repo["full_name"],
                "default_branch": repo["default_branch"],
            }
        if len(repositories) == expected_total:
            return {"installation_id": i, "account_id": account, "repositories": list(repositories.values())}
        if len(batch) < 100:
            raise ValueError("Incomplete repository inventory")
    raise ValueError("Repository inventory limit")

def owner(config,account):
    from services.api.fixtures import PRIMARY_TENANT,OTHER_TENANT
    return config.github_account_tenants.get(account) or ({101:PRIMARY_TENANT,201:OTHER_TENANT}.get(account) if config.github_mode=="recorded" else None)

def safe_repo(config,row):
    info=api(f"/app/installations/{row['installation_id']}",app_jwt(config))
    if info["id"]!=row["installation_id"] or info["app_id"]!=config.github_app_id or info.get("suspended_at") or info.get("target_type")!="Organization" or owner(config,info["account"]["id"])!=row["tenant_id"]:
        raise not_found()
    access=token(config,row["installation_id"],row["repo_id"])
    repo=api(f"/repositories/{row['repo_id']}",access)
    if repo["id"]!=row["repo_id"] or repo["full_name"]!=row["full_name"] or repo["owner"]["id"]!=info["account"]["id"]: raise not_found()
    name=repo["full_name"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",name): raise ValueError("Invalid repository name")
    return "/repos/"+name,access

def seed(config,row,pr):
    if config.github_mode=="recorded" or (config.environment=="development" and config.github_mode=="disabled"):
        from services.api.config import ROOT
        from services.api.fixtures import PRIMARY_TENANT
        if row["tenant_id"]!=PRIMARY_TENANT or row["repo_id"]!=101 or row["installation_id"]!=101 or pr!=7: raise not_found()
        return json.loads((ROOT/"services/api/fixture-data/seed-candidate.json").read_text())
    prefix,access=safe_repo(config,row)
    p=api(prefix+f"/pulls/{pr}",access)
    if not p.get("merged") or p["base"]["repo"]["id"]!=row["repo_id"]: raise not_found()
    after = git_sha(p["merge_commit_sha"])
    commit = api(prefix + "/commits/" + after, access)
    if commit["sha"] != after:
        raise ValueError("Merged commit identity mismatch")
    before = git_sha(commit["parents"][0]["sha"])
    # Compare exact merged trees, not mutable PR head.
    compare=api(prefix+f"/compare/{before}...{after}",access)
    files=compare.get("files",[])
    # An abbreviated compare/patch or a rebase exposing only the final commit is not a complete seed.
    complete=len(files)<300 and len(files)==p.get("changed_files") and sum(f.get("additions",0) for f in files)==p.get("additions") and sum(f.get("deletions",0) for f in files)==p.get("deletions")
    result=[]
    for f in files:
        patch=f.get("patch","")
        if not isinstance(patch,str) or not patch.startswith("@@ ") or f.get("status")=="renamed":
            complete=False
            patch=""
        lines=patch.splitlines()
        if sum(line.startswith("+") for line in lines)!=f.get("additions") or sum(line.startswith("-") for line in lines)!=f.get("deletions"):
            complete=False
        hunks=[digest({"path":f["filename"],"hunk":"@@ "+h}) for h in patch.split("\n@@ ")[1:]]
        if patch.startswith("@@ "):
            first=patch.split("\n@@ ",1)[0]
            hunks.insert(0,digest({"path":f["filename"],"hunk":first}))
        result.append({"path":f["filename"],"hunk_digests":hunks})
    return {"repo_id":row["repo_id"],"pr_number":pr,"seed_before":before,"seed_after":after,"complete":complete,"files":result}

def recorded_pins():
    from services.worker.fixtures import generate
    with TemporaryDirectory() as tmp:
        repos=generate(Path(tmp))
        return {rid:{"before":before,"after":after or before} for rid,(_,before,after) in repos.items()}

def snapshot(config,row,revision):
    """Return pinned file bytes (no execution); caller stores tenant-scoped objects."""
    if config.github_mode in ("recorded","disabled") and config.environment=="development":
        from services.worker.fixtures import generate
        from services.api.fixtures import PRIMARY_TENANT
        import subprocess
        if row["tenant_id"]!=PRIMARY_TENANT or row["installation_id"]!=101: raise not_found()
        with TemporaryDirectory() as tmp:
            repos=generate(Path(tmp))
            if row["repo_id"] not in repos: raise not_found()
            path,b,a=repos[row["repo_id"]]
            commit=revision if revision in (b,a) else (a or b if revision=="main" else None)
            if not commit: raise not_found()
            archive=subprocess.run(["git","-C",str(path),"archive","--format=tar",commit],check=True,capture_output=True).stdout
            return {"repo_id":row["repo_id"],"sha":commit,"archive_digest":sha(archive),"archive":archive}
    prefix,access=safe_repo(config,row)
    c = api(prefix + "/commits/" + quote(revision, safe=""), access)
    commit = git_sha(c["sha"])
    if GIT_SHA.fullmatch(revision.lower()) and commit != revision.lower():
        raise ValueError("Pinned commit identity mismatch")
    tree_id = git_sha(c["commit"]["tree"]["sha"])
    tree = api(prefix + "/git/trees/" + tree_id + "?recursive=1", access)
    if tree["sha"] != tree_id or tree.get("truncated") or len(tree["tree"]) > 10000:
        raise ValueError("Incomplete or mismatched source tree")
    import io,tarfile
    stream=io.BytesIO(); total=0
    with tarfile.open(fileobj=stream,mode="w",format=tarfile.PAX_FORMAT) as out:
        for f in sorted(tree["tree"],key=lambda f:f["path"]):
            if f["type"]=="tree": continue
            from pathlib import PurePosixPath
            p=PurePosixPath(f["path"])
            if p.is_absolute() or ".." in p.parts or f["type"]!="blob" or f["mode"] not in ("100644","100755"): raise ValueError("Unsupported tree member")
            size=f["size"]; total+=size
            if size>4*1024*1024 or total>64*1024*1024: raise ValueError("Source limit exceeded")
            blob_id = git_sha(f["sha"])
            obj = api(prefix + "/git/blobs/" + blob_id, access)
            if obj["sha"] != blob_id or obj["encoding"] != "base64":
                raise ValueError("Blob identity mismatch")
            data = base64.b64decode("".join(obj["content"].splitlines()), validate=True)
            if len(data) != size or hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != blob_id:
                raise ValueError("Blob identity mismatch")
            item=tarfile.TarInfo(str(p)); item.size=size; item.mode=int(f["mode"][-3:],8); out.addfile(item,io.BytesIO(data))
    archive=stream.getvalue()
    return {"repo_id":row["repo_id"],"sha":commit,"archive_digest":sha(archive),"archive":archive}
