"""Single-worker durable QA ledger. Configuration is trusted operator input."""
import fnmatch
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

def git(repo, *args):
    return subprocess.check_output(["git", "-c", "safe.directory="+str(Path(repo).resolve()), "-C", str(repo), *args], text=True, timeout=90).strip()

def stop_process(proc):
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    except ProcessLookupError:
        pass

def command(argv, cwd, env, logfile, timeout, cancelled=lambda:False):
    with open(logfile, "wb") as log:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)
        try:
            deadline=time.monotonic()+timeout
            while True:
                if cancelled():
                    stop_process(proc)
                    return 130
                remaining=deadline-time.monotonic()
                if remaining<=0:
                    stop_process(proc)
                    return 124
                try:
                    return proc.wait(timeout=min(0.5,remaining))
                except subprocess.TimeoutExpired:
                    continue
        finally:
            stop_process(proc)

class Ledger:
    def __init__(self, config, data):
        self.config = config
        self.data = Path(data).resolve()
        self.data.mkdir(parents=True, exist_ok=True)
        self.path = self.data / "ledger.sqlite3"
        self.wake = threading.Event()
        self.run_lock = threading.Lock()
        self.repo_lock = threading.RLock()
        self.cancelled = set()
        with self.db() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS commits(project TEXT, sha TEXT, subject TEXT,
                  files TEXT, features TEXT, discovered TEXT, PRIMARY KEY(project,sha));
              CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, project TEXT, sha TEXT,
                  mode TEXT, state TEXT, created TEXT, finished TEXT, error TEXT, plan TEXT);
              CREATE TABLE IF NOT EXISTS results(run TEXT, case_id TEXT, feature TEXT,
                  fingerprint TEXT, status TEXT, evidence TEXT, started TEXT, finished TEXT,
                  PRIMARY KEY(run,case_id));
              CREATE TABLE IF NOT EXISTS nightly(project TEXT PRIMARY KEY, day TEXT, run TEXT);
              CREATE TABLE IF NOT EXISTS dispatches(repair TEXT PRIMARY KEY, state TEXT, job_id TEXT, session TEXT, error TEXT, created TEXT);
              CREATE TABLE IF NOT EXISTS repairs(id TEXT PRIMARY KEY, issue TEXT UNIQUE, state TEXT, owner TEXT,
                  lease INTEGER, run TEXT, error TEXT, pr_url TEXT, created TEXT);
              CREATE TABLE IF NOT EXISTS schedules(project TEXT PRIMARY KEY, sha TEXT, checked INTEGER, run TEXT, error TEXT);
              CREATE TABLE IF NOT EXISTS generated_features(project TEXT, id TEXT, definition TEXT, PRIMARY KEY(project,id));
              CREATE TABLE IF NOT EXISTS generated_tests(project TEXT, id TEXT, definition TEXT, PRIMARY KEY(project,id));
              CREATE TABLE IF NOT EXISTS issues(id TEXT PRIMARY KEY, project TEXT,
                  feature TEXT, title TEXT, reproduction TEXT, failing_run TEXT,
                  case_id TEXT, fix_sha TEXT, verifying_run TEXT, created TEXT);
            """)
            db.execute("UPDATE dispatches SET state='unknown',error='Interrupted dispatch; inspect Gajae before retry' WHERE state='sending'")
            db.execute("UPDATE runs SET state='interrupted',finished=?,error='Runner restarted' WHERE state='running'", (now(),))
            db.execute("UPDATE results SET status='interrupted',finished=? WHERE status='running'", (now(),))

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=30000")
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                yield db
        finally:
            db.close()

    def project(self, name):
        try:
            p = dict(self.config["projects"][name])
            if p.get("allow_generated_features"):
                with self.db() as db:
                    extra=[json.loads(r["definition"]) for r in db.execute("SELECT definition FROM generated_features WHERE project=? ORDER BY id",(name,))]
                p["features"]=p.get("features",[])+extra
            if p.get("allow_generated_browser_tests"):
                with self.db() as db:
                    extra = [json.loads(r["definition"]) for r in db.execute("SELECT definition FROM generated_tests WHERE project=? ORDER BY id",(name,))]
                p["tests"] = p.get("tests",[]) + extra
            if p.get("remote"):
                from .remote import mirror_path
                p["repo"] = str(mirror_path(self.data,name))
            return p
        except KeyError:
            raise ValueError("Unknown configured project") from None

    def sync(self, project):
        from .remote import sync_mirror
        p = self.project(project)
        if not p.get("remote"):
            raise ValueError("No managed remote configured; update the local checkout externally")
        with self.repo_lock:
            return sync_mirror(Path(p["repo"]),p["remote"])

    def resolve(self, project, ref=None):
        p = self.project(project)
        if p.get("remote") and not Path(p["repo"]).exists():
            self.sync(project)
        ref = ref or p.get("ref", "HEAD")
        if not isinstance(ref, str) or ref.startswith("-"):
            raise ValueError("Invalid ref")
        sha = git(p["repo"], "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
        if not re.fullmatch("[a-f0-9]{40,64}", sha):
            raise ValueError("Invalid commit")
        return sha

    def scan(self, project, ref=None, limit=50):
        p = self.project(project)
        sha = self.resolve(project, ref)
        limit = min(max(int(limit), 1), 500)
        hashes = git(p["repo"], "rev-list", "--first-parent", "-n", str(limit), sha).splitlines()
        out = []
        with self.db() as db:
            for h in hashes:
                files = git(p["repo"], "diff-tree", "--root", "-m", "--first-parent", "--no-commit-id", "--name-only", "-r", h).splitlines()
                features = sorted(f["id"] for f in p.get("features", [])
                                  if any(fnmatch.fnmatch(path, pat) for path in files for pat in f.get("paths", [])))
                subject = git(p["repo"], "show", "-s", "--format=%s", h)
                db.execute("INSERT INTO commits VALUES(?,?,?,?,?,?) ON CONFLICT(project,sha) DO UPDATE SET files=excluded.files,features=excluded.features",
                           (project,h,subject,json.dumps(files),json.dumps(features),now()))
                out.append(dict(sha=h, subject=subject, files=files, features=features,
                                unmapped=not features))
        return out

    def cases(self, p):
        cases = p.get("tests", [])
        ids = [c["id"] for c in cases]
        if len(ids) != len(set(ids)) or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", x) for x in ids):
            raise ValueError("Test IDs must be unique safe identifiers")
        return cases

    def add_feature(self,project,feature_id,description,paths,acceptance):
        p=self.project(project)
        if not p.get("allow_generated_features"):
            raise ValueError("Operator has not enabled feature registration")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}",feature_id) or feature_id in {f["id"] for f in p.get("features",[])}:
            raise ValueError("Feature ID invalid or already registered")
        if not description or len(description)>4000 or not isinstance(paths,list) or not 1<=len(paths)<=50:
            raise ValueError("Provide description and 1–50 path globs")
        if not all(isinstance(x,str) and 0<len(x)<=400 for x in paths):
            raise ValueError("Invalid path glob")
        if not isinstance(acceptance,list) or not 1<=len(acceptance)<=30 or not all(isinstance(x,str) and 0<len(x)<=2000 for x in acceptance):
            raise ValueError("Provide explicit acceptance criteria")
        feature={"id":feature_id,"description":description,"paths":paths,"acceptance":acceptance}
        with self.db() as db:
            db.execute("INSERT INTO generated_features VALUES(?,?,?)",(project,feature_id,json.dumps(feature)))
        return feature

    def definitions(self,project):
        p=self.project(project)
        return {"features":p.get("features",[]),"tests":self.cases(p)}

    def commit_status(self,project,ref=None):
        p=self.project(project)
        sha=self.resolve(project,ref)
        with self.db() as db:
            commit=db.execute("SELECT * FROM commits WHERE project=? AND sha=?",(project,sha)).fetchone()
        if not commit:
            self.scan(project,sha,1)
            with self.db() as db:
                commit=db.execute("SELECT * FROM commits WHERE project=? AND sha=?",(project,sha)).fetchone()
        coverage=self.status(project,sha)
        mapped=json.loads(commit["features"])
        # Map against current feature registry, even when new features were added after scanning.
        files=json.loads(commit["files"])
        mapped=sorted(f["id"] for f in p.get("features",[]) if any(fnmatch.fnmatch(path,pat) for path in files for pat in f.get("paths",[])))
        affected=[f for f in coverage["features"] if f["id"] in mapped]
        unmapped=[path for path in files if not any(fnmatch.fnmatch(path,pat) for f in p.get("features",[]) for pat in f.get("paths",[]))]
        cases=coverage["cases"]
        counts={state:sum(c["status"]==state for c in cases) for state in sorted({c["status"] for c in cases})}
        with self.db() as db:
            runs=[dict(r) for r in db.execute("SELECT id,mode,state,created,finished FROM runs WHERE project=? AND sha=? ORDER BY rowid DESC",(project,sha))]
        return {"sha":sha,"subject":commit["subject"],"files":files,"unmapped_files":unmapped,
                "affected_features":affected,"case_counts":counts,"runs":runs,
                "affected_verified":bool(affected) and not unmapped and all(f["status"]=="verified" for f in affected)}

    def add_browser_test(self, project, test_id, feature, steps):
        p = self.project(project)
        if not p.get("allow_generated_browser_tests") or not p.get("service"):
            raise ValueError("Operator must enable generated browser tests and configure a test service")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}",test_id) or test_id in {c["id"] for c in self.cases(p)}:
            raise ValueError("Test ID invalid or already registered")
        if feature not in {f["id"] for f in p.get("features",[])}:
            raise ValueError("Unknown feature")
        actions={"goto","reload","click","fill","press","visible","hidden","text","count"}
        if not isinstance(steps,list) or not 1<=len(steps)<=50:
            raise ValueError("Provide 1-50 browser steps")
        if not all(isinstance(s,dict) and s.get("action") in actions for s in steps):
            raise ValueError("Unknown step")
        if not any(s["action"] in {"visible","hidden","text","count"} for s in steps):
            raise ValueError("At least one assertion required")
        if len(json.dumps(steps))>32000:
            raise ValueError("Scenario too large")
        case={"id":test_id,"feature":feature,"kind":"browser","steps":steps}
        with self.db() as db:
            db.execute("INSERT INTO generated_tests VALUES(?,?,?)",(project,test_id,json.dumps(case)))
        return case

    def fingerprint(self, p, case):
        return digest({"case":case,"setup":p.get("setup",[]),"service":p.get("service"),
                       "env":p.get("env",{}),"mock_provider":p.get("mock_provider"),"timeout":p.get("timeout",1800)})

    def status(self, project, ref=None):
        p = self.project(project)
        sha = self.resolve(project, ref)
        with self.db() as db:
            rows = db.execute("""SELECT r.*,q.sha,q.state AS run_state FROM results r
                JOIN runs q ON q.id=r.run WHERE q.project=? AND q.sha=?
                ORDER BY r.started DESC, r.rowid DESC""", (project,sha)).fetchall()
        cases = []
        for c in self.cases(p):
            match = next((r for r in rows if r["case_id"]==c["id"] and r["fingerprint"]==self.fingerprint(p,c)),None)
            cases.append({"id":c["id"],"feature":c["feature"],"status":match["status"] if match else "untested",
                          "run":match["run"] if match else None})
        features = []
        for f in p.get("features",[]):
            selected = [c for c in cases if c["feature"]==f["id"]]
            statuses = {c["status"] for c in selected}
            state = "untested" if not selected or statuses=={"untested"} else ("verified" if statuses=={"passed"} else
                    "failed" if "failed" in statuses else "incomplete")
            features.append({"id":f["id"],"description":f.get("description"),"acceptance":f.get("acceptance",[]),"status":state,"cases":selected})
        return {"project":project,"sha":sha,"features":features,"cases":cases}

    def enqueue(self, project, ref=None, mode="full", case_ids=None, base=None):
        p = self.project(project)
        sha = self.resolve(project, ref)
        cases = self.cases(p)
        if mode not in ("full","recent","selected"):
            raise ValueError("mode must be full, recent, or selected")
        if mode=="selected":
            if not case_ids or set(case_ids)-{c["id"] for c in cases}:
                raise ValueError("Select registered test IDs")
            cases = [c for c in cases if c["id"] in case_ids]
        elif mode=="recent":
            if not base:
                raise ValueError("Recent mode requires explicit base ref")
            base_sha = self.resolve(project,base)
            paths = git(p["repo"],"diff","--name-only",base_sha,sha).splitlines()
            matched = {f["id"] for f in p.get("features",[]) if any(
                fnmatch.fnmatch(path,pat) for path in paths for pat in f.get("paths",[]))}
            unmapped = any(not any(fnmatch.fnmatch(path,pat) for f in p.get("features",[])
                                   for pat in f.get("paths",[])) for path in paths)
            if not unmapped:
                cases = [c for c in cases if c["feature"] in matched or c.get("always")]
        if not cases:
            raise ValueError("No registered tests selected")
        run = uuid.uuid4().hex
        plan = {"project":p,"tests":cases}
        with self.db() as db:
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?)",
                       (run,project,sha,mode,"queued",now(),None,None,json.dumps(plan)))
            for c in cases:
                db.execute("INSERT INTO results VALUES(?,?,?,?,?,?,?,?)",
                           (run,c["id"],c["feature"],self.fingerprint(p,c),"queued","{}",None,None))
        self.wake.set()
        return {"run":run,"sha":sha,"state":"queued","cases":[c["id"] for c in cases]}

    def run_status(self, run):
        with self.db() as db:
            r = db.execute("SELECT id,project,sha,mode,state,created,finished,error FROM runs WHERE id=?",(run,)).fetchone()
            if not r:
                raise ValueError("Unknown run")
            rows = db.execute("SELECT * FROM results WHERE run=? ORDER BY case_id",(run,)).fetchall()
        return {**dict(r),"results":[{**dict(x),"evidence":json.loads(x["evidence"])} for x in rows]}

    def history(self, project, limit=30):
        self.project(project)
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT id,sha,mode,state,created,finished,error FROM runs WHERE project=? ORDER BY rowid DESC LIMIT ?",
                                                (project,min(max(limit,1),100)))]

    def report_issue(self, run, case_id, title, reproduction):
        r = self.run_status(run)
        case = next((x for x in r["results"] if x["case_id"]==case_id and x["status"]=="failed"),None)
        if not case:
            raise ValueError("A failed test result is required")
        issue = uuid.uuid4().hex
        with self.db() as db:
            existing=db.execute("SELECT id FROM issues WHERE project=? AND failing_run=? AND case_id=?",(r["project"],run,case_id)).fetchone()
            if existing:
                return existing["id"]
            db.execute("INSERT INTO issues VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (issue,r["project"],case["feature"],title,reproduction,run,case_id,None,None,now()))
        return issue

    def link_fix(self, issue, ref):
        with self.db() as db:
            i = db.execute("SELECT * FROM issues WHERE id=?",(issue,)).fetchone()
            if not i:
                raise ValueError("Unknown issue")
            sha = self.resolve(i["project"],ref)
            original = db.execute("SELECT sha FROM runs WHERE id=?",(i["failing_run"],)).fetchone()["sha"]
            if sha==original:
                raise ValueError("Fix must be a new commit")
            git(self.project(i["project"])["repo"],"merge-base","--is-ancestor",original,sha)
            db.execute("UPDATE issues SET fix_sha=?,verifying_run=NULL WHERE id=?",(sha,issue))
        return sha

    def verify_fix(self, issue, run):
        r = self.run_status(run)
        with self.db() as db:
            i = db.execute("SELECT * FROM issues WHERE id=?",(issue,)).fetchone()
            if not i or r["project"]!=i["project"] or r["sha"]!=i["fix_sha"] or r["state"]!="passed":
                raise ValueError("Passing run at exact linked fix commit required")
            old = db.execute("SELECT fingerprint FROM results WHERE run=? AND case_id=?",
                             (i["failing_run"],i["case_id"])).fetchone()
            if not any(x["case_id"]==i["case_id"] and x["status"]=="passed" and x["fingerprint"]==old["fingerprint"] for x in r["results"]):
                raise ValueError("Same failing test fingerprint must pass")
            db.execute("UPDATE issues SET verifying_run=? WHERE id=?",(run,issue))
        return {"issue":issue,"verified":True,"run":run}

    def issues(self, project):
        self.project(project)
        with self.db() as db:
            return [{**dict(i),"status":"verified" if i["verifying_run"] else "fixed_unverified" if i["fix_sha"] else "open"}
                    for i in db.execute("SELECT * FROM issues WHERE project=? ORDER BY rowid DESC",(project,))]

    def evidence(self, run, filename):
        self.run_status(run)
        if not re.fullmatch(r"[A-Za-z0-9_.-]+",filename) or filename in (".",".."):
            raise ValueError("Invalid evidence filename")
        path = self.data/"evidence"/run/filename
        if path.suffix not in (".log",".json",".txt"):
            raise ValueError("Only text artifacts returned over this tool")
        with path.open("rb") as f:
            f.seek(max(0,path.stat().st_size-65536))
            return f.read().decode("utf-8",errors="replace")

    def repairs(self, project):
        self.project(project)
        with self.db() as db:
            return [dict(r) for r in db.execute("""SELECT q.*, i.project,i.title,i.feature,i.case_id,i.reproduction,
                i.failing_run,i.fix_sha,i.verifying_run FROM repairs q JOIN issues i ON i.id=q.issue
                WHERE i.project=? ORDER BY q.rowid DESC""",(project,))]

    def queue_repair(self, issue):
        with self.db() as db:
            i=db.execute("SELECT id FROM issues WHERE id=?",(issue,)).fetchone()
            if not i:
                raise ValueError("Unknown issue")
            db.execute("INSERT OR IGNORE INTO repairs VALUES(?,?,?,?,?,?,?,?,?)",
                       (uuid.uuid4().hex,issue,"queued",None,None,None,None,None,now()))
            return dict(db.execute("SELECT * FROM repairs WHERE issue=?",(issue,)).fetchone())

    def claim_repair(self, project, owner):
        self.project(project)
        if not owner or len(owner)>120:
            raise ValueError("Provide an agent identifier")
        current=int(time.time())
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT q.id FROM repairs q JOIN issues i ON i.id=q.issue WHERE i.project=?
                AND (q.state='queued' OR (q.state='claimed' AND q.lease<?)) ORDER BY q.rowid LIMIT 1""",
                (project,current)).fetchone()
            if not row:
                return None
            db.execute("UPDATE repairs SET state='claimed',owner=?,lease=?,error=NULL WHERE id=?",(owner,current+3600,row["id"]))
            return dict(db.execute("""SELECT q.*,i.title,i.reproduction,i.failing_run,i.case_id,i.project,
                r.sha AS failing_sha FROM repairs q JOIN issues i ON i.id=q.issue JOIN runs r ON r.id=i.failing_run
                WHERE q.id=?""",(row["id"],)).fetchone())

    def submit_repair(self, repair, owner, ref):
        with self.db() as db:
            row=db.execute("SELECT q.*,i.project FROM repairs q JOIN issues i ON i.id=q.issue WHERE q.id=?",(repair,)).fetchone()
        if not row or row["state"]!="claimed" or row["owner"]!=owner or row["lease"]<int(time.time()):
            raise ValueError("An active claim is required")
        if self.project(row["project"]).get("remote"):
            self.sync(row["project"])
        sha=self.link_fix(row["issue"],ref)
        run=self.enqueue(row["project"],sha,"full")["run"]
        with self.db() as db:
            db.execute("UPDATE repairs SET state='verifying',run=?,lease=NULL WHERE id=?",(run,repair))
        return {"repair":repair,"run":run,"sha":sha}

    def release_repair(self, repair, owner, reason):
        with self.db() as db:
            cur=db.execute("UPDATE repairs SET state='queued',owner=NULL,lease=NULL,error=? WHERE id=? AND state='claimed' AND owner=?",
                           (reason[:2000],repair,owner))
            if cur.rowcount!=1:
                raise ValueError("No matching claim")
        return {"released":repair}

    def reconcile_repairs(self):
        with self.db() as db:
            rows=db.execute("SELECT * FROM repairs WHERE state='verifying'").fetchall()
        for row in rows:
            run=self.run_status(row["run"])
            if run["state"] in ("queued","running"):
                continue
            try:
                self.verify_fix(row["issue"],row["run"])
                state,error="verified",None
            except ValueError as exc:
                state,error="queued",str(exc)
            with self.db() as db:
                db.execute("UPDATE repairs SET state=?,owner=NULL,lease=NULL,error=? WHERE id=? AND state='verifying'",
                           (state,error,row["id"]))

    def create_pr(self, repair, branch):
        from .remote import create_verified_pr
        with self.db() as db:
            row=db.execute("""SELECT q.*,i.project,i.title,i.reproduction,i.fix_sha FROM repairs q
                JOIN issues i ON i.id=q.issue WHERE q.id=?""",(repair,)).fetchone()
        if not row or row["state"]!="verified":
            raise ValueError("Verified repair required")
        p=self.project(row["project"])
        if not p.get("github_pr"):
            raise ValueError("GitHub PR creation is not enabled")
        run=self.run_status(row["run"])
        if run["state"]!="passed" or run["sha"]!=row["fix_sha"] or run["mode"]!="full":
            raise ValueError("Full passing run at fix SHA required")
        expected={c["id"]:self.fingerprint(p,c) for c in self.cases(p)}
        actual={c["case_id"]:c["fingerprint"] for c in run["results"] if c["status"]=="passed"}
        if expected!=actual:
            raise ValueError("Test definitions changed; run full verification again")
        url=create_verified_pr(p["github_pr"],branch,row["fix_sha"],row["title"],row["reproduction"],row["run"])
        with self.db() as db:
            db.execute("UPDATE repairs SET pr_url=? WHERE id=?",(url,repair))
        return url

    def dispatch_status(self,project):
        self.project(project)
        with self.db() as db:
            return [dict(r) for r in db.execute("""SELECT d.*,q.state AS repair_state,i.title FROM dispatches d
                JOIN repairs q ON q.id=d.repair JOIN issues i ON i.id=q.issue WHERE i.project=? ORDER BY d.rowid DESC""",(project,))]

    def dispatch_tick(self):
        from .dispatch import launch_gajae
        for name,p in self.config["projects"].items():
            spec=p.get("gajae_dispatch")
            if not spec or not spec.get("enabled"):
                continue
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                active=db.execute("""SELECT 1 FROM dispatches d JOIN repairs q ON q.id=d.repair
                    JOIN issues i ON i.id=q.issue WHERE i.project=? AND q.state IN ('queued','claimed','verifying')
                    AND d.state IN ('sending','sent','unknown') LIMIT 1""",(name,)).fetchone()
                if active:
                    continue
                row=db.execute("""SELECT q.id FROM repairs q JOIN issues i ON i.id=q.issue
                    LEFT JOIN dispatches d ON d.repair=q.id WHERE i.project=? AND q.state='queued'
                    AND d.repair IS NULL ORDER BY q.rowid LIMIT 1""",(name,)).fetchone()
                if not row:
                    continue
                repair=row["id"]
                db.execute("INSERT INTO dispatches VALUES(?,?,?,?,?,?)",(repair,"sending",None,None,None,now()))
            try:
                result=launch_gajae({**spec,"project":name},repair)
                with self.db() as db:
                    db.execute("UPDATE dispatches SET state='sent',job_id=?,session=? WHERE repair=?",
                               (result["job_id"],result["session"],repair))
            except Exception as exc:
                with self.db() as db:
                    db.execute("UPDATE dispatches SET state='unknown',error=? WHERE repair=?",
                               (type(exc).__name__+": dispatch failed; inspect Gajae before retry",repair))

    def reset_dispatch(self,repair):
        with self.db() as db:
            row=db.execute("SELECT state FROM repairs WHERE id=?",(repair,)).fetchone()
            if not row or row["state"]!="queued":
                raise ValueError("Only queued repairs can be reset")
            db.execute("DELETE FROM dispatches WHERE repair=? AND state!='sending'",(repair,))
        return {"repair":repair,"reset":True}

    def schedule_tick(self):
        self.reconcile_repairs()
        self.dispatch_tick()
        for name, p in self.config["projects"].items():
            interval=int(p.get("schedule_interval_seconds",0))
            if interval<=0 and p.get("nightly_utc_hour") is None:
                continue
            current=int(time.time())
            with self.db() as db:
                previous=db.execute("SELECT * FROM schedules WHERE project=?",(name,)).fetchone()
            due=interval>0 and (not previous or current-previous["checked"]>=max(60,interval))
            nightly=p.get("nightly_utc_hour")
            day=time.strftime("%Y-%m-%d",time.gmtime())
            with self.db() as db:
                night=db.execute("SELECT day FROM nightly WHERE project=?",(name,)).fetchone()
            night_due=nightly is not None and time.gmtime().tm_hour>=int(nightly) and (not night or night["day"]!=day)
            if not due and not night_due:
                continue
            last_sha=previous["sha"] if previous else None
            last_run=previous["run"] if previous else None
            error=None
            try:
                if p.get("remote"):
                    self.sync(name)
                sha=self.resolve(name)
                if night_due:
                    self.scan(name,sha,50)
                    result=self.enqueue(name,sha)
                    last_sha,last_run=sha,result["run"]
                    with self.db() as db:
                        db.execute("INSERT OR REPLACE INTO nightly VALUES(?,?,?)",(name,day,last_run))
                elif due and sha!=last_sha:
                    self.scan(name,sha,50)
                    result=self.enqueue(name,sha,mode="recent",base=last_sha) if last_sha and p.get("schedule_mode")=="recent" else self.enqueue(name,sha)
                    last_sha=sha
                    last_run=result["run"]
            except Exception as exc:
                error=str(exc)
            with self.db() as db:
                db.execute("INSERT INTO schedules VALUES(?,?,?,?,?) ON CONFLICT(project) DO UPDATE SET sha=excluded.sha,checked=excluded.checked,run=excluded.run,error=excluded.error",
                           (name,last_sha,current,last_run,error))

    def scheduler(self):
        while True:
            try:
                self.schedule_tick()
                if self.config.get("evidence_retention_days"):
                    self.prune_evidence(self.config["evidence_retention_days"])
            except Exception:
                import logging
                logging.exception("Scheduler tick failed")
            time.sleep(15)

    def commit_history(self, project, limit=50):
        self.project(project)
        with self.db() as db:
            return [{**dict(r),"files":json.loads(r["files"]),"features":json.loads(r["features"])}
                    for r in db.execute("SELECT * FROM commits WHERE project=? ORDER BY discovered DESC,rowid ASC LIMIT ?",
                                        (project,min(max(limit,1),500)))]

    def cancel(self, run):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            r=db.execute("SELECT state FROM runs WHERE id=?",(run,)).fetchone()
            if not r or r["state"] not in ("queued","running"):
                raise ValueError("Run is not active")
            if r["state"]=="queued":
                db.execute("UPDATE runs SET state='cancelled',finished=? WHERE id=?",(now(),run))
                db.execute("UPDATE results SET status='cancelled',finished=? WHERE run=?",(now(),run))
            else:
                self.cancelled.add(run)
        return {"run":run,"cancel_requested":True}

    def finish_cancelled(self,run):
        with self.db() as db:
            db.execute("UPDATE runs SET state='cancelled',finished=?,error=NULL WHERE id=?",(now(),run))
            db.execute("UPDATE results SET status='cancelled',finished=? WHERE run=? AND status IN ('queued','running')",(now(),run))
        self.cancelled.discard(run)

    def prune_evidence(self, days):
        cutoff=time.time()-max(1,int(days))*86400
        with self.db() as db:
            protected={r[0] for r in db.execute("SELECT failing_run FROM issues UNION SELECT verifying_run FROM issues WHERE verifying_run IS NOT NULL")}
            rows=db.execute("SELECT id FROM runs WHERE state NOT IN ('queued','running')").fetchall()
        removed=0
        for row in rows:
            path=self.data/"evidence"/row["id"]
            if row["id"] not in protected and path.is_dir() and not path.is_symlink() and path.stat().st_mtime<cutoff:
                shutil.rmtree(path)
                removed+=1
        return removed

    def worker(self):
        while True:
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                r = db.execute("SELECT * FROM runs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
                if r:
                    db.execute("UPDATE runs SET state='running' WHERE id=?",(r["id"],))
            if not r:
                self.wake.wait(2)
                self.wake.clear()
                continue
            try:
                with self.run_lock:
                    if r["id"] in self.cancelled:
                        self.finish_cancelled(r["id"])
                    else:
                        self.execute(r)
            except Exception as exc:
                if r["id"] in self.cancelled:
                    self.finish_cancelled(r["id"])
                    continue
                with self.db() as db:
                    db.execute("UPDATE runs SET state='error',finished=?,error=? WHERE id=?",(now(),str(exc),r["id"]))
                    db.execute("UPDATE results SET status='blocked',finished=? WHERE run=? AND status IN ('queued','running')",(now(),r["id"]))

    def execute(self,r):
        from .browser import browser_test, wait_ready, ensure_port_free
        run = r["id"]
        cancelled=lambda:run in self.cancelled
        plan = json.loads(r["plan"])
        p = plan["project"]
        evidence = self.data/"evidence"/run
        evidence.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="qa-review-") as tmp:
            root = Path(tmp)/"repo"
            home = Path(tmp)/"home"
            home.mkdir()
            # Deliberately do not pass the MCP bearer token or service environment.
            env = {"PATH":os.environ["PATH"],"HOME":str(home),"CI":"true","TMPDIR":tmp,
                   "LANG":"C.UTF-8","CARGO_HOME":str(home/".cargo")}
            for key in ("PLAYWRIGHT_BROWSERS_PATH","RUSTUP_HOME"):
                if key in os.environ:
                    env[key]=os.environ[key]
            env.update({"GIT_CONFIG_COUNT":"1","GIT_CONFIG_KEY_0":"safe.directory",
                        "GIT_CONFIG_VALUE_0":str(Path(p["repo"]).resolve())})
            env.update(p.get("env",{}))
            if command(["git","clone","--no-local","--",str(Path(p["repo"]).resolve()),str(root)],
                       tmp,env,evidence/"clone.log",180,cancelled):
                raise RuntimeError("Clone failed; inspect clone.log")
            if command(["git","checkout","--detach",r["sha"]],root,env,evidence/"checkout.log",90,cancelled):
                raise RuntimeError("Checkout failed; inspect checkout.log")
            if git(root,"rev-parse","HEAD")!=r["sha"]:
                raise RuntimeError("Checkout SHA mismatch")
            timeout = int(p.get("timeout",1800))
            for n,argv in enumerate(p.get("setup",[])):
                if command(argv,root,env,evidence/f"setup-{n}.log",timeout,cancelled):
                    raise RuntimeError(f"Setup {n} failed; inspect setup-{n}.log")
            from .mock_provider import start_mock
            mock=start_mock(p,home)
            service = None
            service_log = None
            service_error = None
            failed = False
            try:
                for c in plan["tests"]:
                    if cancelled():
                        break
                    cid=c["id"]
                    with self.db() as db:
                        db.execute("UPDATE results SET status='running',started=? WHERE run=? AND case_id=?",(now(),run,cid))
                    try:
                        if c["kind"]=="command":
                            name=cid+".log"
                            code=command(c["argv"],root,env,evidence/name,int(c.get("timeout",timeout)),cancelled)
                            result={"exit_code":code,"files":[name]}
                            ok=code==0
                        elif c["kind"]=="browser":
                            s=p["service"]
                            if service_error:
                                raise RuntimeError(service_error)
                            if service is None:
                                try:
                                    ensure_port_free(s["url"])
                                    service_log=open(evidence/"service.log","wb")
                                    service=subprocess.Popen(s["argv"],cwd=root,env=env,stdout=service_log,stderr=subprocess.STDOUT,start_new_session=True)
                                    wait_ready(s["url"],service,int(s.get("ready_timeout",120)))
                                except Exception as exc:
                                    service_error="Test service startup failed: "+str(exc)
                                    if service is not None:
                                        stop_process(service)
                                    raise RuntimeError(service_error) from exc
                            if service.poll() is not None:
                                service_error="Test service exited"
                                raise RuntimeError(service_error)
                            ok,result=browser_test(s["url"],c,evidence)
                            if service.poll() is not None or "net::ERR_CONNECTION_REFUSED" in (result.get("error") or ""):
                                service_error="Test service became unavailable"
                                result["infrastructure_error"]=True
                                ok=False
                        else:
                            raise ValueError("Unknown test kind")
                    except Exception as exc:
                        ok=False
                        result={"error":str(exc),"infrastructure_error":True,"files":["service.log"] if (evidence/"service.log").exists() else []}
                    failed |= not ok
                    with self.db() as db:
                        db.execute("UPDATE results SET status=?,evidence=?,finished=? WHERE run=? AND case_id=?",
                                   ("passed" if ok else "blocked" if result.get("infrastructure_error") else "failed",json.dumps(result),now(),run,cid))
            finally:
                if service is not None:
                    stop_process(service)
                if service_log is not None:
                    service_log.close()
                if mock:
                    mock.shutdown()
                    mock.server_close()
        if cancelled():
            self.finish_cancelled(run)
            return
        with self.db() as db:
            db.execute("UPDATE runs SET state=?,finished=? WHERE id=?",("failed" if failed else "passed",now(),run))
        with self.db() as db:
            is_repair_run=db.execute("SELECT 1 FROM repairs WHERE run=?",(run,)).fetchone() is not None
        if p.get("auto_queue_repairs") and not is_repair_run:
            for result in self.run_status(run)["results"]:
                if result["status"]=="failed":
                    issue=self.report_issue(run,result["case_id"],"Failed: "+result["case_id"],
                                            "Reproduce using recorded run "+run)
                    self.queue_repair(issue)
