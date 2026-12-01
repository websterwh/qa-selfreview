"""Deterministic browser steps, isolated browser context, trace and screenshot."""
import json
import time
import socket
from urllib.parse import urljoin, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def origin(url):
    u=urlsplit(url)
    return (u.scheme,u.hostname,u.port or (443 if u.scheme=="https" else 80))

def ensure_port_free(url):
    host=origin(url)[1]
    if host not in ("localhost","127.0.0.1","::1"):
        raise ValueError("Test service must be on loopback")
    try:
        with socket.create_connection((host,origin(url)[2]),timeout=1):
            raise RuntimeError("Test port is already occupied; refusing to test another instance")
    except OSError:
        pass

def wait_ready(url, proc, timeout):
    if origin(url)[1] not in ("localhost","127.0.0.1","::1"):
        raise ValueError("Test service must be on loopback")
    opener=build_opener(NoRedirect())
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        if proc.poll() is not None:
            raise RuntimeError("Test service exited before ready")
        try:
            with opener.open(url,timeout=2) as response:
                if 200<=response.status<300:
                    return
        except OSError:
            pass
        time.sleep(0.5)
    raise TimeoutError("Test service not ready")

def browser_test(base,c,evidence):
    from playwright.sync_api import sync_playwright, expect
    cid=c["id"]
    files=[cid+".png",cid+".zip",cid+".json"]
    events=[]
    ok=False
    error=None
    with sync_playwright() as p:
        browser=p.chromium.launch()
        context=browser.new_context(viewport=c.get("viewport",{"width":1440,"height":900}))
        context.tracing.start(screenshots=True,snapshots=True,sources=True)
        page=context.new_page()
        page.set_default_timeout(min(int(c.get("step_timeout_ms",10000)),60000))
        page.on("console",lambda msg: events.append({"console":msg.type,"text":msg.text[:2000]}))
        page.on("pageerror",lambda exc: events.append({"pageerror":str(exc)}))
        page.on("requestfailed",lambda req: events.append({"requestfailed":req.url,"failure":req.failure}))
        page.on("response",lambda res: events.append({"http_error":res.status,"url":res.url}) if res.status>=400 else None)
        # Only same-origin requests by default; use local mock services through app proxy.
        context.route("**/*",lambda route: route.continue_() if origin(route.request.url)==origin(base) else route.abort())
        try:
            assertions=0
            for s in c["steps"]:
                action=s["action"]
                if action=="goto":
                    url=urljoin(base,s["path"])
                    if origin(url)!=origin(base):
                        raise ValueError("Cross-origin navigation not allowed")
                    page.goto(url,wait_until="domcontentloaded")
                elif action=="reload":
                    page.reload(wait_until="domcontentloaded")
                else:
                    loc=page.locator(s["selector"])
                    if action=="click":
                        loc.click()
                    elif action=="fill":
                        loc.fill(s["value"])
                    elif action=="press":
                        loc.press(s["key"])
                    elif action=="visible":
                        expect(loc).to_be_visible()
                        assertions+=1
                    elif action=="hidden":
                        expect(loc).to_be_hidden()
                        assertions+=1
                    elif action=="text":
                        expect(loc).to_contain_text(s["value"])
                        assertions+=1
                    elif action=="count":
                        expect(loc).to_have_count(int(s["value"]))
                        assertions+=1
                    else:
                        raise ValueError("Unknown browser action: "+action)
            if not assertions:
                raise ValueError("Browser scenario needs at least one assertion")
            if c.get("fail_on_pageerror",True) and any("pageerror" in e for e in events):
                raise AssertionError("Uncaught page error")
            ok=True
        except Exception as exc:
            error=str(exc)
        finally:
            try:
                events.append({"accessibility_snapshot":page.locator("body").aria_snapshot(timeout=5000)[:40000]})
            except Exception:
                pass
            try:
                page.screenshot(path=str(evidence/files[0]),timeout=5000)
            except Exception:
                files.remove(cid+".png")
            context.tracing.stop(path=str(evidence/(cid+".zip")))
            context.close()
            browser.close()
    (evidence/(cid+".json")).write_text(json.dumps({"events":events[-1000:],"error":error},indent=2))
    return ok,{"files":files,"error":error}
