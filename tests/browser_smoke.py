import functools
import http.server
import tempfile
import threading
import unittest
from pathlib import Path
from selfreview.browser import browser_test

class BrowserSmoke(unittest.TestCase):
    def test_real_chromium(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"index.html").write_text("<h1>QA ready</h1><button onclick=\"this.textContent='Done'\">Run</button>")
            handler=functools.partial(http.server.SimpleHTTPRequestHandler,directory=tmp)
            server=http.server.ThreadingHTTPServer(("127.0.0.1",0),handler)
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                ok,result=browser_test(f"http://127.0.0.1:{server.server_port}/",{"id":"smoke","steps":[{"action":"goto","path":"/"},{"action":"click","selector":"button"},{"action":"text","selector":"button","value":"Done"}]},root)
                self.assertTrue(ok,result)
                self.assertTrue((root/"smoke.zip").exists())
            finally:
                server.shutdown()
                server.server_close()

class ExplorationSmoke(unittest.TestCase):
    def test_interactive_record_and_save(self):
        import json, subprocess, time
        from selfreview.core import Ledger
        from selfreview.explore import Explorer
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"repo"
            root.mkdir()
            for args in [("init","-q"),("config","user.email","qa@example.test"),("config","user.name","QA")]:
                subprocess.run(["git","-C",str(root),*args],check=True)
            (root/"index.html").write_text("<button onclick=\"this.textContent='Done'\">Run</button>")
            subprocess.run(["git","-C",str(root),"add","."],check=True)
            subprocess.run(["git","-C",str(root),"commit","-qm","fixture"],check=True)
            config={"projects":{"demo":{"repo":str(root),"allow_generated_browser_tests":True,
               "service":{"argv":["python3","-m","http.server","18763","--bind","127.0.0.1"],"url":"http://127.0.0.1:18763/"},
               "features":[{"id":"ui","paths":["*"]}],"tests":[]}}}
            ledger=Ledger(config,Path(tmp)/"data")
            explorer=Explorer(ledger)
            session=explorer.start("demo")["id"]
            for _ in range(100):
                status=explorer.status(session)
                if status["state"]!="starting": break
                time.sleep(.2)
            self.assertEqual(status["state"],"ready",status)
            try:
                self.assertTrue(explorer.action(session,{"action":"click","selector":"button"})["ok"])
                self.assertTrue(explorer.action(session,{"action":"text","selector":"button","value":"Done"})["ok"])
                self.assertEqual(explorer.save(session,"recorded","ui")["id"],"recorded")
            finally:
                explorer.close(session)
                for _ in range(50):
                    if explorer.status(session)["state"]!="ready": break
                    time.sleep(.1)
