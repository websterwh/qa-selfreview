"""Read-only dashboard; authenticated by the server wrapper."""
import html
import re
from urllib.parse import parse_qs, quote
from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse

def esc(value):
    return html.escape(str(value if value is not None else ""),quote=True)

def table(headers,rows):
    return "<table><thead><tr>"+"".join("<th>"+esc(h)+"</th>" for h in headers)+"</tr></thead><tbody>"+ "".join("<tr>"+"".join("<td>"+esc(v)+"</td>" for v in row)+"</tr>" for row in rows)+"</tbody></table>"

def render(ledger,name):
    nav=" ".join('<a href="/?project='+quote(p,safe="")+'">'+esc(p)+'</a>' for p in ledger.config["projects"])
    parts=['<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>QA SelfReview</title><style>body{font:15px system-ui;margin:2rem auto;max-width:1180px;padding:0 1rem;background:#12151b;color:#eee}a{color:#91c4ff}section{margin:2rem 0;overflow:auto}table{width:100%;border-collapse:collapse}td,th{padding:.65rem;text-align:left;border-bottom:1px solid #444;vertical-align:top}th{color:#aaa}code{overflow-wrap:anywhere}nav a{margin-right:1rem}h2{font-size:1.2rem}small{color:#aaa}</style><h1>QA SelfReview</h1><nav>'+nav+'</nav>']
    if not name:
        return "".join(parts)+ "<p>No projects configured.</p></html>"
    parts.append("<h2>"+esc(name)+"</h2>")
    try:
        coverage=ledger.status(name)
        parts.append("<p>Exact commit: <code>"+esc(coverage["sha"])+"</code></p>")
        parts.append("<section><h2>Feature coverage</h2>"+table(["Feature","State","Tests"],[(x["id"],x["status"],len(x["cases"])) for x in coverage["features"]])+"</section>")
        parts.append("<section><h2>Test cases</h2>"+table(["Test","Feature","State","Run"],[(x["id"],x["feature"],x["status"],x["run"]) for x in coverage["cases"]])+"</section>")
    except Exception as exc:
        parts.append("<p>Coverage unavailable: "+esc(exc)+"</p>")
    parts.append("<section><h2>Issues and fixes</h2>"+table(["Issue","Feature","State","Fix SHA"],[(x["title"],x["feature"],x["status"],x["fix_sha"]) for x in ledger.issues(name)])+"</section>")
    parts.append("<section><h2>Repair queue</h2>"+table(["Issue","State","Agent","Verification run","PR"],[(x["title"],x["state"],x["owner"],x["run"],x["pr_url"]) for x in ledger.repairs(name)])+"</section>")
    commits=[]
    for x in ledger.commit_history(name,20):
        with ledger.db() as db:
            counts=dict(db.execute("SELECT r.status,COUNT(*) FROM results r JOIN runs q ON q.id=r.run WHERE q.project=? AND q.sha=? GROUP BY r.status",(name,x["sha"])).fetchall())
        commits.append((x["sha"][:12],x["subject"],", ".join(x["features"]) or "Unmapped",len(x["files"]),", ".join(f"{k}: {v}" for k,v in counts.items()) or "No runs"))
    parts.append("<section><h2>Commit ledger</h2>"+table(["SHA","Subject","Features","Files","Recorded attempts"],commits)+"</section>")
    parts.append("<section><h2>Runs and evidence</h2>")
    for r in ledger.history(name):
        detail=ledger.run_status(r["id"])
        parts.append("<details><summary>"+esc(r["sha"][:12]+" · "+r["state"]+" · "+r["created"])+"</summary>")
        if r["error"]:
            parts.append("<p>"+esc(r["error"])+"</p>")
        for result in detail["results"]:
            parts.append("<p>"+esc(result["case_id"]+" — "+result["status"])+" ")
            for file in result["evidence"].get("files",[]):
                parts.append('<a href="/evidence/'+quote(r["id"],safe="")+'/'+quote(file,safe="")+'">'+esc(file)+'</a> ')
            parts.append("</p>")
        parts.append("</details>")
    return "".join(parts)+"</section></html>"

async def response(ledger,scope,receive,send):
    if scope.get("method") not in ("GET","HEAD"):
        result=PlainTextResponse("Method not allowed",status_code=405)
    elif scope["path"]=="/":
        names=list(ledger.config["projects"])
        name=parse_qs(scope["query_string"].decode()).get("project",[names[0] if names else None])[0]
        if name is not None and name not in names:
            result=PlainTextResponse("Unknown project",status_code=404)
        else:
            from starlette.concurrency import run_in_threadpool
            result=HTMLResponse(await run_in_threadpool(render,ledger,name),headers={"Cache-Control":"no-store","Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"})
    else:
        match=re.fullmatch(r"/evidence/([a-f0-9]{32})/([A-Za-z0-9_.-]+)",scope["path"])
        if not match or match[2] in (".",".."):
            result=PlainTextResponse("Not found",status_code=404)
        else:
            path=ledger.data/"evidence"/match[1]/match[2]
            if not path.is_file() or path.is_symlink():
                result=PlainTextResponse("Not found",status_code=404)
            else:
                result=FileResponse(path,filename=match[2],headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
    await result(scope,receive,send)
