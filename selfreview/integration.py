"""Run selected configured tests in the foreground for CI."""
import argparse
import json
from pathlib import Path
from .core import Ledger, now

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",required=True)
    parser.add_argument("--data",required=True)
    parser.add_argument("--project",required=True)
    parser.add_argument("--ref")
    parser.add_argument("--cases",nargs="+",required=True)
    args=parser.parse_args()
    ledger=Ledger(json.loads(Path(args.config).read_text()),args.data)
    if ledger.project(args.project).get("remote"):
        ledger.sync(args.project)
    run=ledger.enqueue(args.project,args.ref,"selected",args.cases)["run"]
    with ledger.db() as db:
        row=db.execute("SELECT * FROM runs WHERE id=?",(run,)).fetchone()
        db.execute("UPDATE runs SET state='running' WHERE id=?",(run,))
    try:
        ledger.execute(row)
    except Exception as exc:
        with ledger.db() as db:
            db.execute("UPDATE runs SET state='error',finished=?,error=? WHERE id=?",(now(),str(exc),run))
            db.execute("UPDATE results SET status='blocked',finished=? WHERE run=? AND status IN ('queued','running')",(now(),run))
    result=ledger.run_status(run)
    print(json.dumps(result,indent=2))
    if result["state"]!="passed":
        raise SystemExit(1)

if __name__=="__main__":
    main()
