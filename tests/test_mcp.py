import tempfile
import unittest
from pathlib import Path

from starlette.testclient import TestClient
from selfreview.core import Ledger
from selfreview.server import Bearer, create_mcp

class MCPTests(unittest.TestCase):
    def test_authenticated_mcp_and_dashboard(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger=Ledger({"projects":{}},Path(tmp))
            token="a"*32
            mcp=create_mcp(ledger)
            app=Bearer(mcp.streamable_http_app(),token,ledger)
            with TestClient(app,base_url="http://qa-selfreview:8765") as client:
                self.assertEqual(client.get("/").status_code,401)
                self.assertEqual(client.get("/",auth=("qa",token)).status_code,200)
                headers={"Authorization":"Bearer "+token,"Accept":"application/json, text/event-stream"}
                msg={"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"qa-test","version":"1"}}}
                self.assertEqual(client.post("/mcp",json=msg,headers={"Accept":"application/json, text/event-stream"}).status_code,401)
                init=client.post("/mcp",json=msg,headers=headers)
                self.assertEqual(init.status_code,200,init.text)
                self.assertIn("result",init.json(),init.text)
                headers["MCP-Protocol-Version"]=init.json()["result"]["protocolVersion"]
                response=client.post("/mcp",json={"jsonrpc":"2.0","id":2,"method":"tools/list"},headers=headers)
                self.assertEqual(response.status_code,200,response.text)
                self.assertIn("qa_run_tests",{x["name"] for x in response.json()["result"]["tools"]})
                response=client.post("/mcp",json={"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"qa_projects","arguments":{}}},headers=headers)
                self.assertEqual(response.status_code,200,response.text)
                self.assertFalse(response.json()["result"].get("isError",False),response.text)
