"""Operator-configured GitHub mirrors and verified pull requests."""
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

def mirror_path(data,name):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}",name) or name in (".",".."):
        raise ValueError("Invalid managed project name")
    return data/"mirrors"/(name+".git")

def sync_mirror(path,remote):
    if not re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?",remote):
        raise ValueError("Managed mirrors support public HTTPS GitHub repositories only")
    path.parent.mkdir(parents=True,exist_ok=True)
    env={"PATH":os.environ["PATH"],"HOME":str(path.parent),"GIT_TERMINAL_PROMPT":"0"}
    if not path.exists():
        tmp=path.with_suffix(".tmp")
        if tmp.exists():
            import shutil
            shutil.rmtree(tmp)
        subprocess.run(["git","clone","--mirror","--",remote,str(tmp)],env=env,check=True,timeout=300,capture_output=True)
        tmp.rename(path)
    else:
        actual=subprocess.check_output(["git","-C",str(path),"remote","get-url","origin"],env=env,text=True,timeout=30).strip()
        if actual!=remote:
            raise ValueError("Configured remote differs from existing mirror")
        subprocess.run(["git","-C",str(path),"fetch","--prune","origin"],env=env,check=True,timeout=300,capture_output=True)
    return {"repo":str(path),"synced":True}

def github(method,path,body=None):
    token=os.environ.get("QA_GITHUB_TOKEN")
    if not token:
        raise ValueError("QA_GITHUB_TOKEN is not configured")
    headers={"Authorization":"Bearer "+token,"Accept":"application/vnd.github+json",
             "X-GitHub-Api-Version":"2022-11-28","User-Agent":"qa-selfreview"}
    if body is not None:
        headers["Content-Type"]="application/json"
    req=Request("https://api.github.com"+path,data=json.dumps(body).encode() if body is not None else None,headers=headers,method=method)
    with urlopen(req,timeout=30) as response:
        return json.load(response)

def create_verified_pr(config,branch,sha,title,reproduction,run):
    repo=config["repository"]
    base=config.get("base","main")
    prefix=config.get("branch_prefix","qa/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",repo):
        raise ValueError("Invalid GitHub repository")
    if not branch.startswith(prefix) or branch==base or not re.fullmatch(r"[A-Za-z0-9_./-]+",branch):
        raise ValueError("Fix branch must use configured prefix")
    endpoint="/repos/"+repo
    remote=github("GET",endpoint+"/git/ref/heads/"+quote(branch,safe="/"))
    if remote["object"]["sha"]!=sha:
        raise ValueError("Remote branch no longer points to verified SHA")
    owner=repo.split("/")[0]
    existing=github("GET",endpoint+"/pulls?"+urlencode({"state":"open","head":owner+":"+branch,"base":base}))
    if existing:
        return existing[0]["html_url"]
    body="QA SelfReview verified this exact commit: "+sha+"\n\nRun: "+run+"\n\nReproduction: "+reproduction[:5000]
    pr=github("POST",endpoint+"/pulls",{"title":("QA: "+title)[:240],"body":body,"head":branch,"base":base,"draft":True})
    return pr["html_url"]
