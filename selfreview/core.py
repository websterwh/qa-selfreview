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

def command(argv, cwd, env, logfile, timeout):
    with open(logfile, "wb") as log:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            stop_process(proc)
            return 124

class Ledger:
    def __init__(self, config, data):
        self.config = config
        self.data = Path(data).resolve()
        self.data.mkdir(parents=True, exist_ok=True)
        self.path = self.data / "ledger.sqlite3"
        self.wake = threading.Event()
        with self.db() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS commits(project TEXT, sha TEXT, subject TEXT,
                  files TEXT, features TEXT, discovered TEXT, PRIMARY KEY(project,sha));
              CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, project TEXT, sha TEXT,
                  mode TEXT, state TEXT, created TEXT, finished TEXT, error TEXT, plan TEXT);
              CREATE TABLE IF NOT EXISTS results(run TEXT, case_id TEXT, feature TEXT,
                  fingerprint TEXT, status TEXT, evidence TEXT, started TEXT, finished TEXT,
                  PRIMARY KEY(run,case_id));
              CREATE TABLE IF NOT EXISTS schedules(project TEXT PRIMARY KEY, sha TEXT, checked INTEGER, run TEXT, error TEXT);
              CREATE TABLE IF NOT EXISTS generated_tests(project TEXT, id TEXT, definition TEXT, PRIMARY KEY(project,id));
              CREATE TABLE IF NOT EXISTS issues(id TEXT PRIMARY KEY, project TEXT,
                  feature TEXT, title TEXT, reproduction TEXT, failing_run TEXT,
                  case_id TEXT, fix_sha TEXT, verifying_run TEXT, created TEXT);
            """)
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
            if p.get("allow_generated_browser_tests"):
                with self.db() as db:
                    extra = [json.loads(r["definition"]) for r in db.execute("SELECT definition FROM generated_tests WHERE project=? ORDER BY id",(name,))]
                p["tests"] = p.get("tests",[]) + extra
            return p
        except KeyError:
            raise ValueError("Unknown configured project") from None

    def resolve(self, project, ref=None):
        p = self.project(project)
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
                       "env":p.get("env",{}),"timeout":p.get("timeout",1800)})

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
            features.append({"id":f["id"],"status":state,"cases":selected})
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

    def schedule_tick(self):
        for name, p in self.config["projects"].items():
            interval=int(p.get("schedule_interval_seconds",0))
            if interval<=0:
                continue
            current=int(time.time())
            with self.db() as db:
                previous=db.execute("SELECT * FROM schedules WHERE project=?",(name,)).fetchone()
            if previous and current-previous["checked"]<max(60,interval):
                continue
            last_sha=previous["sha"] if previous else None
            last_run=previous["run"] if previous else None
            error=None
            try:
                sha=self.resolve(name)
                if sha!=last_sha:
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

    def worker(self):
        while True:
            with self.db() as db:
                r = db.execute("SELECT * FROM runs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
                if r:
                    db.execute("UPDATE runs SET state='running' WHERE id=?",(r["id"],))
            if not r:
                self.wake.wait(2)
                self.wake.clear()
                continue
            try:
                self.execute(r)
            except Exception as exc:
                with self.db() as db:
                    db.execute("UPDATE runs SET state='error',finished=?,error=? WHERE id=?",(now(),str(exc),r["id"]))
                    db.execute("UPDATE results SET status='blocked',finished=? WHERE run=? AND status IN ('queued','running')",(now(),r["id"]))

    def execute(self,r):
        from .browser import browser_test, wait_ready, ensure_port_free
        run = r["id"]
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
                       tmp,env,evidence/"clone.log",180):
                raise RuntimeError("Clone failed; inspect clone.log")
            if command(["git","checkout","--detach",r["sha"]],root,env,evidence/"checkout.log",90):
                raise RuntimeError("Checkout failed; inspect checkout.log")
            if git(root,"rev-parse","HEAD")!=r["sha"]:
                raise RuntimeError("Checkout SHA mismatch")
            timeout = int(p.get("timeout",1800))
            for n,argv in enumerate(p.get("setup",[])):
                if command(argv,root,env,evidence/f"setup-{n}.log",timeout):
                    raise RuntimeError(f"Setup {n} failed; inspect setup-{n}.log")
            service = None
            service_log = None
            failed = False
            try:
                for c in plan["tests"]:
                    cid=c["id"]
                    with self.db() as db:
                        db.execute("UPDATE results SET status='running',started=? WHERE run=? AND case_id=?",(now(),run,cid))
                    try:
                        if c["kind"]=="command":
                            name=cid+".log"
                            code=command(c["argv"],root,env,evidence/name,int(c.get("timeout",timeout)))
                            result={"exit_code":code,"files":[name]}
                            ok=code==0
                        elif c["kind"]=="browser":
                            s=p["service"]
                            if service is None:
                                ensure_port_free(s["url"])
                                service_log=open(evidence/"service.log","wb")
                                service=subprocess.Popen(s["argv"],cwd=root,env=env,stdout=service_log,stderr=subprocess.STDOUT,start_new_session=True)
                                wait_ready(s["url"],service,int(s.get("ready_timeout",120)))
                            if service.poll() is not None:
                                raise RuntimeError("Test service exited")
                            ok,result=browser_test(s["url"],c,evidence)
                        else:
                            raise ValueError("Unknown test kind")
                    except Exception as exc:
                        ok=False
                        result={"error":str(exc),"infrastructure_error":True}
                    failed |= not ok
                    with self.db() as db:
                        db.execute("UPDATE results SET status=?,evidence=?,finished=? WHERE run=? AND case_id=?",
                                   ("passed" if ok else "blocked" if result.get("infrastructure_error") else "failed",json.dumps(result),now(),run,cid))
            finally:
                if service is not None:
                    stop_process(service)
                if service_log is not None:
                    service_log.close()
        with self.db() as db:
            db.execute("UPDATE runs SET state=?,finished=? WHERE id=?",("failed" if failed else "passed",now(),run))
