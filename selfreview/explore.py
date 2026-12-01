"""One independent Chromium exploration actor. No caller-supplied JavaScript or URLs."""
import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urljoin
from .browser import ensure_port_free, wait_ready, origin
from .core import command, stop_process, git

class Explorer:
    def __init__(self, ledger):
        self.ledger=ledger
        self.lock=threading.Lock()
        self.sessions={}

    def start(self, project, ref=None):
        p=self.ledger.project(project)
        if not p.get("service"):
            raise ValueError("Project has no isolated service")
        sha=self.ledger.resolve(project,ref)
        with self.lock:
            if any(s["state"] in ("starting","ready") for s in self.sessions.values()):
                raise ValueError("An exploration is already active")
            ident=uuid.uuid4().hex
            s={"id":ident,"project":project,"sha":sha,"state":"starting","error":None,
               "queue":queue.Queue(maxsize=8),"steps":[{"action":"goto","path":"/"}]}
            self.sessions[ident]=s
            # Bound in-memory history.
            for key in list(self.sessions)[:-20]:
                if self.sessions[key]["state"] not in ("starting","ready"):
                    del self.sessions[key]
        threading.Thread(target=self._run,args=(s,p),daemon=True).start()
        return self.status(ident)

    def get(self,ident):
        with self.lock:
            if ident not in self.sessions:
                raise ValueError("Unknown exploration")
            return self.sessions[ident]

    def status(self,ident):
        s=self.get(ident)
        return {k:s[k] for k in ("id","project","sha","state","error")}|{"steps":len(s["steps"])}

    def action(self,ident,step):
        s=self.get(ident)
        if s["state"]!="ready":
            raise ValueError("Exploration is not ready")
        if not isinstance(step,dict) or len(json.dumps(step))>12000:
            raise ValueError("Invalid step")
        response=queue.Queue(maxsize=1)
        s["queue"].put((step,response),timeout=2)
        try:
            result=response.get(timeout=40)
        except queue.Empty:
            raise TimeoutError("Action timed out; inspect exploration status") from None
        return result

    def close(self,ident):
        return self.action(ident,{"action":"close"})

    def save(self,ident,test_id,feature):
        s=self.get(ident)
        steps=list(s["steps"])
        return self.ledger.add_browser_test(s["project"],test_id,feature,steps)

    def _run(self,s,p):
        from playwright.sync_api import sync_playwright, expect
        folder=self.ledger.data/"exploration"/s["id"]
        folder.mkdir(parents=True,exist_ok=True)
        service=None
        mock=None
        try:
            with self.ledger.run_lock, tempfile.TemporaryDirectory(prefix="qa-explore-") as tmp:
                root=Path(tmp)/"repo"
                home=Path(tmp)/"home"
                home.mkdir()
                env={"PATH":os.environ["PATH"],"HOME":str(home),"CI":"true","TMPDIR":tmp,
                     "LANG":"C.UTF-8","CARGO_HOME":str(home/".cargo"),"GIT_CONFIG_COUNT":"1",
                     "GIT_CONFIG_KEY_0":"safe.directory","GIT_CONFIG_VALUE_0":str(Path(p["repo"]).resolve())}
                for key in ("PLAYWRIGHT_BROWSERS_PATH","RUSTUP_HOME"):
                    if key in os.environ:
                        env[key]=os.environ[key]
                env.update(p.get("env",{}))
                if command(["git","clone","--no-local","--",p["repo"],str(root)],tmp,env,folder/"clone.log",180):
                    raise RuntimeError("Clone failed")
                if command(["git","checkout","--detach",s["sha"]],root,env,folder/"checkout.log",90):
                    raise RuntimeError("Checkout failed")
                if git(root,"rev-parse","HEAD")!=s["sha"]:
                    raise RuntimeError("Checkout mismatch")
                for i,argv in enumerate(p.get("setup",[])):
                    if command(argv,root,env,folder/f"setup-{i}.log",int(p.get("timeout",1800))):
                        raise RuntimeError(f"Setup {i} failed")
                from .mock_provider import start_mock
                mock=start_mock(p,home)
                base=p["service"]["url"]
                ensure_port_free(base)
                with (folder/"service.log").open("wb") as log:
                    service=subprocess.Popen(p["service"]["argv"],cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
                    try:
                        wait_ready(base,service,int(p["service"].get("ready_timeout",120)))
                        with sync_playwright() as pw:
                            browser=pw.chromium.launch()
                            context=browser.new_context(viewport={"width":1440,"height":900})
                            context.route("**/*",lambda route: route.continue_() if origin(route.request.url)==origin(base) else route.abort())
                            page=context.new_page()
                            page.set_default_timeout(10000)
                            events=[]
                            page.on("console",lambda msg: events.append({"console":msg.type,"text":msg.text[:1000]}))
                            page.on("pageerror",lambda exc: events.append({"pageerror":str(exc)}))
                            context.tracing.start(screenshots=True,snapshots=True,sources=True)
                            try:
                                page.goto(base,wait_until="domcontentloaded")
                                s["state"]="ready"
                                deadline=time.monotonic()+min(int(p.get("exploration_max_seconds",1800)),3600)
                                while time.monotonic()<deadline:
                                    try:
                                        step,response=s["queue"].get(timeout=min(10,max(0.1,deadline-time.monotonic())))
                                    except queue.Empty:
                                        continue
                                    action=step.get("action")
                                    if action=="close":
                                        response.put({"closed":True})
                                        break
                                    try:
                                        if action not in ("snapshot","screenshot"):
                                            if len(s["steps"])>=50:
                                                raise ValueError("Recorded scenario limit reached")
                                            if action=="goto":
                                                target=urljoin(base,step["path"])
                                                if origin(target)!=origin(base):
                                                    raise ValueError("Cross-origin navigation refused")
                                                page.goto(target,wait_until="domcontentloaded")
                                            elif action=="reload":
                                                page.reload(wait_until="domcontentloaded")
                                            else:
                                                loc=page.locator(step["selector"])
                                                if action=="click": loc.click()
                                                elif action=="fill": loc.fill(step["value"])
                                                elif action=="press": loc.press(step["key"])
                                                elif action=="visible": expect(loc).to_be_visible()
                                                elif action=="hidden": expect(loc).to_be_hidden()
                                                elif action=="text": expect(loc).to_contain_text(step["value"])
                                                elif action=="count": expect(loc).to_have_count(int(step["value"]))
                                                else: raise ValueError("Unsupported action")
                                            s["steps"].append(step)
                                        page.screenshot(path=str(folder/"latest.png"),timeout=5000)
                                        snapshot=page.locator("body").aria_snapshot(timeout=5000)[:40000]
                                        response.put({"ok":True,"url":page.url,"snapshot":snapshot,"events":events[-30:],"screenshot":"latest.png"})
                                    except Exception as exc:
                                        response.put({"ok":False,"error":str(exc),"url":page.url})
                            finally:
                                context.tracing.stop(path=str(folder/"trace.zip"))
                                context.close()
                                browser.close()
                    finally:
                        stop_process(service)
                        service=None
                s["state"]="closed"
        except Exception as exc:
            s["state"]="error"
            s["error"]=str(exc)
        finally:
            if service: stop_process(service)
            if mock: mock.shutdown(); mock.server_close()
            (folder/"steps.json").write_text(json.dumps(s["steps"],indent=2))
