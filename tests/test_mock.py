import json
import tempfile
import unittest
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from selfreview.mock_provider import start_mock

class MockTests(unittest.TestCase):
    def test_deterministic_completions(self):
        with tempfile.TemporaryDirectory() as tmp:
            server=start_mock({"mock_provider":{"port":0,"home_files":{"fixture.txt":"test"}}},Path(tmp))
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            url=f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
            def ask(text,stream=False):
                req=Request(url,data=json.dumps({"messages":[{"role":"user","content":text}],"stream":stream}).encode(),headers={"Content-Type":"application/json"})
                with urlopen(req,timeout=6) as response: return response.read()
            self.assertIn(b"QA_MOCK_OK",ask("hello"))
            self.assertIn(b"QA_MOCK_SECOND",ask("[QA_SECOND]",True))
            with self.assertRaises(HTTPError): ask("[QA_ERROR]")
            self.assertEqual((Path(tmp)/"fixture.txt").read_text(),"test")
