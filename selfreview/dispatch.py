"""Optional API-key authenticated Gajae repair job dispatcher."""
import json
import os
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def launch_gajae(spec, repair):
    base=spec["url"].rstrip("/")
    parsed=urlsplit(base)
    if parsed.scheme not in ("http","https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Invalid Gajae base URL")
    key=os.environ.get("QA_GAJAE_API_KEY")
    if not key:
        raise ValueError("QA_GAJAE_API_KEY is required for automatic dispatch")
    owner="qa-dispatch-"+repair
    prompt=(
        "Use QA SelfReview MCP. Claim one repair for project "+spec["project"]+" with owner "+owner+". "
        "If there is no queued repair, stop. Inspect failing evidence, create an isolated git worktree at failing_sha, "
        "reproduce and fix, preserve existing tests and add regression coverage. Commit and push qa/<repair-id>. "
        "Submit the claimed repair via qa_submit_repair using the same owner. If blocked, release the claim "
        "with the reason. Do not merge. Only create a draft PR after independently verified results."
    )
    body={"message":prompt,"projectPath":spec["project_path"],"appSessionId":owner}
    for key_name in ("model","effort"):
        if spec.get(key_name):
            body[key_name]=spec[key_name]
    request=Request(base+"/api/gjc/jobs",data=json.dumps(body).encode(),
                    headers={"Content-Type":"application/json","Accept":"application/json","X-API-Key":key},method="POST")
    with build_opener(NoRedirect()).open(request,timeout=30) as response:
        result=json.load(response)
    if not isinstance(result.get("jobId"),str) or not result["jobId"]:
        raise ValueError("Gajae did not return a job ID")
    return {"job_id":result["jobId"],"session":result.get("appSessionId",owner)}
