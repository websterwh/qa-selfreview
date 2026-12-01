import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from selfreview.core import Ledger

class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/"repo"
        self.root.mkdir()
        self.git("init","-q")
        self.git("config","user.email","qa@example.test")
        self.git("config","user.name","QA")
        self.commit("bad")
        self.config={"projects":{"demo":{"repo":str(self.root),"features":[{"id":"demo","paths":["*"]}],
                     "tests":[{"id":"check","feature":"demo","kind":"command","argv":["python3","check.py"]}]}}}
        self.ledger=Ledger(self.config,Path(self.tmp.name)/"data")
    def git(self,*args):
        return subprocess.check_output(["git","-C",str(self.root),*args],text=True).strip()
    def commit(self,kind):
        (self.root/"check.py").write_text("raise SystemExit("+("1" if kind=="bad" else "0")+")")
        self.git("add",".")
        self.git("commit","-qm",kind)
    def execute(self,run):
        with self.ledger.db() as db:
            r=db.execute("SELECT * FROM runs WHERE id=?",(run,)).fetchone()
            db.execute("UPDATE runs SET state='running' WHERE id=?",(run,))
        self.ledger.execute(r)
        return self.ledger.run_status(run)
    def test_failure_fix_and_freshness(self):
        self.assertEqual(self.ledger.status("demo")["features"][0]["status"],"untested")
        run=self.ledger.enqueue("demo")["run"]
        self.assertEqual(self.execute(run)["state"],"failed")
        issue=self.ledger.report_issue(run,"check","Example","Run check")
        self.commit("good")
        self.assertEqual(self.ledger.status("demo")["features"][0]["status"],"untested")
        self.ledger.link_fix(issue,"HEAD")
        new=self.ledger.enqueue("demo")["run"]
        self.assertEqual(self.execute(new)["state"],"passed")
        self.assertTrue(self.ledger.verify_fix(issue,new)["verified"])
        self.assertEqual(self.ledger.status("demo")["features"][0]["status"],"verified")
        self.config["projects"]["demo"]["tests"][0]["argv"]=["true"]
        self.assertEqual(self.ledger.status("demo")["features"][0]["status"],"untested")
    def test_scan_and_selection(self):
        self.assertEqual(self.ledger.scan("demo")[0]["features"],["demo"])
        with self.assertRaises(ValueError):
            self.ledger.enqueue("demo",mode="selected",case_ids=["missing"])
    def test_generated_browser_test(self):
        p=self.config["projects"]["demo"]
        steps=[{"action":"goto","path":"/"},{"action":"visible","selector":"h1"}]
        with self.assertRaises(ValueError):
            self.ledger.add_browser_test("demo","ui","demo",steps)
        p["allow_generated_browser_tests"]=True
        p["service"]={"argv":["python3","-m","http.server"],"url":"http://127.0.0.1:8000/"}
        self.ledger.add_browser_test("demo","ui","demo",steps)
        self.assertIn("ui",[c["id"] for c in self.ledger.status("demo")["cases"]])
        with self.assertRaises(ValueError):
            self.ledger.add_browser_test("demo","ui","demo",steps)
    def test_repair_queue(self):
        run=self.ledger.enqueue("demo")["run"]
        self.execute(run)
        issue=self.ledger.report_issue(run,"check","Example","Run check")
        task=self.ledger.queue_repair(issue)
        claim=self.ledger.claim_repair("demo","agent-one")
        self.assertEqual(task["id"],claim["id"])
        self.assertIsNone(self.ledger.claim_repair("demo","agent-two"))
        self.commit("good")
        submitted=self.ledger.submit_repair(task["id"],"agent-one","HEAD")
        self.execute(submitted["run"])
        self.ledger.reconcile_repairs()
        self.assertEqual(self.ledger.repairs("demo")[0]["state"],"verified")
    def test_scheduler(self):
        p=self.config["projects"]["demo"]
        p["schedule_interval_seconds"]=60
        self.ledger.schedule_tick()
        self.ledger.schedule_tick()
        self.assertEqual(len(self.ledger.history("demo")),1)
        self.assertEqual(len(self.ledger.commit_history("demo")),1)
    def test_cancel_queued(self):
        run=self.ledger.enqueue("demo")["run"]
        self.ledger.cancel(run)
        result=self.ledger.run_status(run)
        self.assertEqual(result["state"],"cancelled")
        self.assertEqual(result["results"][0]["status"],"cancelled")
    def test_dynamic_feature_and_commit_status(self):
        p=self.config["projects"]["demo"]
        p["allow_generated_features"]=True
        self.ledger.add_feature("demo","new","new acceptance",["*.py"],["check the script"])
        status=self.ledger.commit_status("demo")
        self.assertEqual({f["id"] for f in status["affected_features"]},{"demo","new"})
        self.assertFalse(status["affected_verified"])
        self.assertEqual(status["case_counts"],{"untested":1})
    def test_dispatch_deduplication(self):
        from unittest.mock import patch
        run=self.ledger.enqueue("demo")["run"]
        self.execute(run)
        issue=self.ledger.report_issue(run,"check","Example","Run check")
        self.ledger.queue_repair(issue)
        self.config["projects"]["demo"]["gajae_dispatch"]={"enabled":True,"url":"http://example","project_path":"/demo"}
        with patch("selfreview.dispatch.launch_gajae",return_value={"job_id":"job-1","session":"s"}) as launch:
            self.ledger.dispatch_tick()
            self.ledger.dispatch_tick()
            self.assertEqual(launch.call_count,1)
        self.assertEqual(self.ledger.dispatch_status("demo")[0]["job_id"],"job-1")
    def test_startup_failure_blocks_all_browser_cases(self):
        p=self.config["projects"]["demo"]
        p["service"]={"argv":["python3","-c","raise SystemExit(1)"],"url":"http://127.0.0.1:18764/","ready_timeout":2}
        p["tests"]=[{"id":x,"feature":"demo","kind":"browser","steps":[{"action":"visible","selector":"body"}]} for x in ("a","b")]
        p["auto_queue_repairs"]=True
        run=self.ledger.enqueue("demo")["run"]
        result=self.execute(run)
        self.assertEqual([x["status"] for x in result["results"]],["blocked","blocked"])
        self.assertEqual(self.ledger.repairs("demo"),[])
    def test_restart(self):
        run=self.ledger.enqueue("demo")["run"]
        with self.ledger.db() as db:
            db.execute("UPDATE runs SET state='running' WHERE id=?",(run,))
        fresh=Ledger(self.config,self.ledger.data)
        self.assertEqual(fresh.run_status(run)["state"],"interrupted")

if __name__=="__main__":
    unittest.main()
