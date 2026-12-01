"""MCP stdio or authenticated Streamable HTTP; one supervisor per data directory."""
import argparse
import base64
import fcntl
import hmac
import json
import os
import threading
from pathlib import Path

from .core import Ledger

def create_mcp(ledger):
    from mcp.server.fastmcp import FastMCP
    from .explore import Explorer
    explorer=Explorer(ledger)
    mcp=FastMCP("QA SelfReview",host="0.0.0.0",stateless_http=True,json_response=True)

    @mcp.tool()
    def qa_explore_start(project:str,ref:str|None=None) -> dict:
        """Start isolated interactive Chromium exploration. Poll status until ready."""
        return explorer.start(project,ref)

    @mcp.tool()
    def qa_explore_status(session:str) -> dict:
        """Check exploration startup, ready, closed or error status."""
        return explorer.status(session)

    @mcp.tool()
    def qa_explore_step(session:str,step:dict) -> dict:
        """Execute one browser step and return accessibility snapshot. Actions: snapshot, screenshot, goto, reload, click, fill, press, visible, hidden, text, count."""
        return explorer.action(session,step)

    @mcp.tool()
    def qa_explore_screenshot(session:str):
        """Capture and return current exploratory screenshot as MCP image."""
        from mcp.server.fastmcp.utilities.types import Image
        result=explorer.action(session,{"action":"screenshot"})
        if not result.get("ok"):
            raise ValueError(result.get("error","Screenshot failed"))
        path=ledger.data/"exploration"/session/"latest.png"
        return Image(path=str(path))

    @mcp.tool()
    def qa_explore_save(session:str,test_id:str,feature:str) -> dict:
        """Promote recorded actions and assertions to append-only regression test."""
        return explorer.save(session,test_id,feature)

    @mcp.tool()
    def qa_explore_close(session:str) -> dict:
        """Stop browser and isolated application, releasing runner."""
        return explorer.close(session)

    @mcp.tool()
    def qa_projects() -> list[str]:
        """List configured repositories."""
        return list(ledger.config["projects"])

    @mcp.tool()
    def qa_sync(project:str) -> dict:
        """Fetch operator-configured public GitHub mirror."""
        return ledger.sync(project)

    @mcp.tool()
    def qa_dispatch_status(project:str) -> list:
        """List optional Gajae dispatch attempts and associated job IDs."""
        return ledger.dispatch_status(project)

    @mcp.tool()
    def qa_reset_dispatch(repair:str) -> dict:
        """Retry only after checking that no previous Gajae job remains active."""
        return ledger.reset_dispatch(repair)

    @mcp.tool()
    def qa_repairs(project:str) -> list:
        """List durable repair queue and verification status."""
        return ledger.repairs(project)

    @mcp.tool()
    def qa_queue_repair(issue:str) -> dict:
        """Queue an existing issue for a coding agent."""
        return ledger.queue_repair(issue)

    @mcp.tool()
    def qa_claim_repair(project:str,owner:str) -> dict|None:
        """Claim next repair for one hour; use a unique agent ID."""
        return ledger.claim_repair(project,owner)

    @mcp.tool()
    def qa_release_repair(repair:str,owner:str,reason:str) -> dict:
        """Return a blocked repair to queue."""
        return ledger.release_repair(repair,owner,reason)

    @mcp.tool()
    def qa_submit_repair(repair:str,owner:str,ref:str) -> dict:
        """Submit a committed descendant fix and automatically queue full verification."""
        return ledger.submit_repair(repair,owner,ref)

    @mcp.tool()
    def qa_create_pr(repair:str,branch:str) -> str:
        """Open a draft PR for a verified fix if operator enabled GitHub and provided a token."""
        return ledger.create_pr(repair,branch)

    @mcp.tool()
    def qa_register_feature(project:str,feature_id:str,description:str,paths:list[str],acceptance:list[str]) -> dict:
        """Register a new feature and acceptance criteria; operator opt-in required."""
        return ledger.add_feature(project,feature_id,description,paths,acceptance)

    @mcp.tool()
    def qa_definitions(project:str) -> dict:
        """List the current feature registry and all test definitions."""
        return ledger.definitions(project)

    @mcp.tool()
    def qa_commit_status(project:str,ref:str|None=None) -> dict:
        """Show affected features, unmapped files, exact-commit test status and run history."""
        return ledger.commit_status(project,ref)

    @mcp.tool()
    def qa_scan_commits(project:str,ref:str|None=None,limit:int=50) -> list:
        """Scan first-parent commit history; identify mapped and unmapped changes."""
        return ledger.scan(project,ref,limit)

    @mcp.tool()
    def qa_commit_history(project:str,limit:int=50) -> list:
        """Read persisted commit ledger, including paths and mapped features."""
        return ledger.commit_history(project,limit)

    @mcp.tool()
    def qa_coverage(project:str,ref:str|None=None) -> dict:
        """Actual recorded coverage at the exact commit and current test fingerprints."""
        return ledger.status(project,ref)

    @mcp.tool()
    def qa_add_browser_test(project:str,test_id:str,feature:str,steps:list[dict]) -> dict:
        """Register a new append-only browser scenario; requires operator opt-in. No shell or arbitrary JS."""
        return ledger.add_browser_test(project,test_id,feature,steps)

    @mcp.tool()
    def qa_run_tests(project:str,ref:str|None=None,mode:str="full",case_ids:list[str]|None=None,base:str|None=None) -> dict:
        """Queue a full, selected, or recent test run; recent requires explicit base. Poll qa_run_status."""
        return ledger.enqueue(project,ref,mode,case_ids,base)

    @mcp.tool()
    def qa_cancel_run(run:str) -> dict:
        """Cancel queued tests or request running tests stop at the next safe boundary."""
        return ledger.cancel(run)

    @mcp.tool()
    def qa_run_status(run:str) -> dict:
        """Poll durable status and test evidence filenames."""
        return ledger.run_status(run)

    @mcp.tool()
    def qa_history(project:str,limit:int=30) -> list:
        """List previous runs including interrupted runs."""
        return ledger.history(project,limit)

    @mcp.tool()
    def qa_evidence(run:str,filename:str) -> str:
        """Read up to 64 KiB from the end of a text evidence artifact."""
        return ledger.evidence(run,filename)

    @mcp.tool()
    def qa_report_issue(run:str,case_id:str,title:str,reproduction:str) -> str:
        """Record an issue backed by an actual failed test."""
        return ledger.report_issue(run,case_id,title,reproduction)

    @mcp.tool()
    def qa_link_fix(issue:str,ref:str) -> str:
        """Link an existing descendant fix commit; does not assert verification."""
        return ledger.link_fix(issue,ref)

    @mcp.tool()
    def qa_verify_fix(issue:str,run:str) -> dict:
        """Require same test fingerprint to pass at exact fix SHA in a passing run."""
        return ledger.verify_fix(issue,run)

    @mcp.tool()
    def qa_issues(project:str) -> list:
        """List open, fixed but unverified, and verified issues."""
        return ledger.issues(project)

    return mcp

class Bearer:
    def __init__(self,app,token,ledger):
        self.app=app
        self.ledger=ledger
        self.expected=("Bearer "+token).encode()
        self.basic=b"Basic "+base64.b64encode(("qa:"+token).encode())
    async def __call__(self,scope,receive,send):
        if scope["type"]=="http":
            headers=dict(scope["headers"])
            dashboard=scope.get("path")=="/" or scope.get("path","").startswith("/evidence/")
            provided=headers.get(b"authorization",b"")
            if not hmac.compare_digest(provided,self.expected) and not (dashboard and hmac.compare_digest(provided,self.basic)):
                await send({"type":"http.response.start","status":401,"headers":[(b"content-type",b"text/plain"),(b"www-authenticate",b'Basic realm="QA SelfReview"' if dashboard else b"Bearer")]})
                await send({"type":"http.response.body","body":b"Unauthorized"})
                return
            if dashboard:
                from .dashboard import response
                await response(self.ledger,scope,receive,send)
                return
        await self.app(scope,receive,send)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",default=os.getenv("QA_CONFIG","config.json"))
    parser.add_argument("--data",default=os.getenv("QA_DATA","data"))
    parser.add_argument("--transport",choices=["stdio","http"],default="stdio")
    parser.add_argument("--host",default="127.0.0.1")
    parser.add_argument("--port",type=int,default=8765)
    args=parser.parse_args()
    token=os.getenv("QA_TOKEN","")
    if args.transport=="http" and len(token)<32:
        parser.error("HTTP requires QA_TOKEN of at least 32 characters")
    data=Path(args.data).resolve()
    data.mkdir(parents=True,exist_ok=True)
    lock=(data/"supervisor.lock").open("w")
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        parser.error("Another supervisor owns this data directory")
    ledger=Ledger(json.loads(Path(args.config).read_text()),data)
    mcp=create_mcp(ledger)
    threading.Thread(target=ledger.worker,daemon=True).start()
    threading.Thread(target=ledger.scheduler,daemon=True).start()
    if args.transport=="stdio":
        mcp.run()
    else:
        import uvicorn
        uvicorn.run(Bearer(mcp.streamable_http_app(),token,ledger),host=args.host,port=args.port)

if __name__=="__main__":
    main()
