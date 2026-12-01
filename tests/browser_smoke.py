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
