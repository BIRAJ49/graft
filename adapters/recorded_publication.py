"""Durable fictional GitHub provider, independent of the control-plane transaction.

Only the enrolled synthetic repository is supported. No credentials or network.
SQLite represents the remote ref/PR/check service and commits before returning.
"""
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from services.api.fixtures import PRIMARY_TENANT
from domain.artifacts import read_blob

class LostResponse(RuntimeError): pass
class Conflict(RuntimeError): pass

class RecordedProvider:
    def __init__(self, root, tenant, repo):
        if str(tenant)!=str(PRIMARY_TENANT) or repo!=102:
            raise ValueError("Outside the recorded publication catalog")
        self.root=Path(root)
        self.path=self.root/"recorded-publication.sqlite3"
        self.repo=repo

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.row_factory=sqlite3.Row
            c.execute("BEGIN IMMEDIATE")
            c.execute("CREATE TABLE IF NOT EXISTS repository (id INTEGER PRIMARY KEY, base TEXT NOT NULL, enabled INTEGER NOT NULL, epoch INTEGER NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS branches (name TEXT PRIMARY KEY, head TEXT NOT NULL, intent TEXT NOT NULL, tree TEXT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS prs (number INTEGER PRIMARY KEY AUTOINCREMENT, branch TEXT UNIQUE NOT NULL, intent TEXT NOT NULL, head TEXT NOT NULL, state TEXT NOT NULL, merge_sha TEXT, revision INTEGER NOT NULL, body TEXT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS commits (sha TEXT PRIMARY KEY, tree TEXT NOT NULL, archive TEXT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS checks (sha TEXT NOT NULL, context TEXT NOT NULL, name TEXT NOT NULL, app INTEGER NOT NULL, source TEXT NOT NULL, workflow_path TEXT NOT NULL, workflow_blob_sha TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(sha,context,name,app,source,workflow_path,workflow_blob_sha))")
            c.execute("CREATE TABLE IF NOT EXISTS merge_groups (branch TEXT PRIMARY KEY, head TEXT NOT NULL, checked_sha TEXT NOT NULL)")
            yield c

    def enroll(self, base, epoch=1):
        with self.db() as c:
            c.execute("INSERT OR IGNORE INTO repository VALUES (102,?,1,?)",(base,epoch))

    def status(self):
        with self.db() as c:
            r=c.execute("SELECT * FROM repository WHERE id=102").fetchone()
            if not r:raise Conflict("provider_not_enrolled")
            return dict(r)

    def register_commit(self, sha, tree, archive):
        read_blob(self.root,archive,max_bytes=64*1024*1024)
        with self.db() as c:
            c.execute("INSERT OR IGNORE INTO commits VALUES (?,?,?)",(sha,tree,archive))
            if tuple(c.execute("SELECT tree,archive FROM commits WHERE sha=?",(sha,)).fetchone())!=(tree,archive):
                raise Conflict("commit_identity_conflict")

    def commit(self, sha):
        with self.db() as c:
            r=c.execute("SELECT * FROM commits WHERE sha=?",(sha,)).fetchone()
            return dict(r) if r else None

    def find(self, branch):
        with self.db() as c:
            ref=c.execute("SELECT * FROM branches WHERE name=?",(branch,)).fetchone()
            pr=c.execute("SELECT * FROM prs WHERE branch=?",(branch,)).fetchone()
            return dict(ref) if ref else None,dict(pr) if pr else None

    def snapshot(self, branch):
        with self.db() as c:
            repository = c.execute("SELECT * FROM repository WHERE id=102").fetchone()
            if repository is None:
                raise Conflict("provider_not_enrolled")
            ref = c.execute("SELECT * FROM branches WHERE name=?", (branch,)).fetchone()
            return dict(repository), dict(ref) if ref else None, self._observe_pr(c, branch)

    def _observe_pr(self, c, branch):
        row = c.execute("SELECT * FROM prs WHERE branch=?", (branch,)).fetchone()
        if row is None:
            return None
        observed = dict(row)
        contexts = []
        if row["state"] in ("open", "merged"):
            contexts.append(("head", row["head"]))
            group = c.execute(
                "SELECT checked_sha FROM merge_groups WHERE branch=? AND head=?", (branch, row["head"])
            ).fetchone()
            if group:
                contexts.append(("merge_group", group["checked_sha"]))
            if row["state"] == "merged":
                contexts.append(("merge_result", row["merge_sha"]))
        observed["checks"] = [(context, sha, self._read_checks(c, sha, context)) for context, sha in contexts]
        return observed

    def publish(self, intent, *, expected_head=None, lose_response=False):
        # Atomic provider-enforced compare-and-set, including base and epoch.
        with self.db() as c:
            r=c.execute("SELECT * FROM repository WHERE id=102").fetchone()
            if not r or not r["enabled"] or r["epoch"]!=intent["writer_epoch"] or r["base"]!=intent["base_sha"]:
                raise Conflict("provider_fence")
            branch=intent["branch"]; identity=intent["pr_id"]; head=intent["published_sha"]
            commit=c.execute("SELECT tree FROM commits WHERE sha=?",(head,)).fetchone()
            if not commit or commit["tree"]!=intent["tested_tree"]:raise Conflict("candidate_tree_mismatch")
            ref=c.execute("SELECT * FROM branches WHERE name=?",(branch,)).fetchone()
            if ref and (ref["intent"]!=identity or ref["head"] not in (expected_head,head)):
                raise Conflict("maintainer_head")
            if ref and ref["head"]==head and ref["tree"]!=intent["tested_tree"]:raise Conflict("candidate_tree_mismatch")
            if not ref:
                if expected_head is not None:raise Conflict("expected_head_missing")
                c.execute("INSERT INTO branches VALUES (?,?,?,?)",(branch,head,identity,intent["tested_tree"]))
            elif ref["head"]!=head:
                changed=c.execute("UPDATE branches SET head=?,tree=? WHERE name=? AND head=? AND intent=?",(head,intent["tested_tree"],branch,expected_head,identity)).rowcount
                if changed!=1:raise Conflict("expected_head_changed")
            pr=c.execute("SELECT * FROM prs WHERE branch=?",(branch,)).fetchone()
            if pr and (pr["intent"]!=identity or pr["head"]!=head):raise Conflict("maintainer_head")
            if not pr:
                # Stable fictional number across independent recorded test stores.
                from uuid import UUID
                number=(UUID(identity).int & ((1<<52)-1)) or 1
                c.execute("INSERT INTO prs(number,branch,intent,head,state,revision,body) VALUES (?,?,?,?,'open',1,?)",(number,branch,identity,head,intent["body"]))
            result = self._observe_pr(c, branch)
        if lose_response:raise LostResponse("Recorded remote commit succeeded; response lost")
        return result

    def merge_group(self,branch,head):
        with self.db() as c:
            r=c.execute("SELECT checked_sha FROM merge_groups WHERE branch=? AND head=?",(branch,head)).fetchone()
            return r["checked_sha"] if r else None

    def set_merge_group(self,branch,head,checked):
        if not self.commit(checked):raise Conflict("unknown_merge_group")
        with self.db() as c:
            if not c.execute("SELECT 1 FROM prs WHERE branch=? AND head=? AND state='open'",(branch,head)).fetchone():raise Conflict("stale_head")
            c.execute("INSERT OR REPLACE INTO merge_groups VALUES (?,?,?)",(branch,head,checked))
            c.execute("UPDATE prs SET revision=revision+1 WHERE branch=?",(branch,))

    def checks(self, sha, context):
        with self.db() as c:
            return self._read_checks(c, sha, context)

    @staticmethod
    def _read_checks(c, sha, context):
        return [dict(r) for r in c.execute(
            """SELECT * FROM checks WHERE sha=? AND context=?
               ORDER BY name,app,source,workflow_path,workflow_blob_sha""", (sha, context)
        )]

    # Test-provider administration only; never exposed as HTTP mutation routes.
    def set_base(self, sha):
        if not self.commit(sha):raise Conflict("unknown_commit")
        with self.db() as c:c.execute("UPDATE repository SET base=? WHERE id=102",(sha,))

    def set_enabled(self, enabled):
        with self.db() as c:c.execute("UPDATE repository SET enabled=? WHERE id=102",(int(enabled),))

    def set_epoch(self, epoch):
        with self.db() as c:c.execute("UPDATE repository SET epoch=? WHERE id=102",(epoch,))

    def edit(self, branch, head):
        commit=self.commit(head)
        if not commit:raise Conflict("unknown_commit")
        with self.db() as c:
            pr = c.execute("SELECT head FROM prs WHERE branch=? AND state='open'", (branch,)).fetchone()
            if pr is None:
                raise Conflict("not_open")
            if pr["head"] == head:
                return
            c.execute("DELETE FROM merge_groups WHERE branch=?", (branch,))
            c.execute("UPDATE prs SET head=?,revision=revision+1 WHERE branch=?", (head, branch))
            c.execute("UPDATE branches SET head=?,tree=? WHERE name=?",(head,commit["tree"],branch))

    def close(self, branch, merge_sha=None):
        if merge_sha and not self.commit(merge_sha):raise Conflict("unknown_merge")
        with self.db() as c:
            if c.execute("UPDATE prs SET state=?,merge_sha=?,revision=revision+1 WHERE branch=? AND state='open'",("merged" if merge_sha else "closed",merge_sha,branch)).rowcount!=1:raise Conflict("not_open")

    def check(self, sha, context, name, app, result, source="github_app",workflow_path="",workflow_blob_sha=""):
        if not self.commit(sha) or result not in ("passed","failed","unresolved"):raise Conflict("invalid_check")
        with self.db() as c:
            c.execute("INSERT OR REPLACE INTO checks VALUES (?,?,?,?,?,?,?,?)",(sha,context,name,app,source,workflow_path,workflow_blob_sha,result))
            # Provider revision represents a fresh observation, not webhook delivery order.
            c.execute("UPDATE prs SET revision=revision+1 WHERE state IN ('open','merged')")
