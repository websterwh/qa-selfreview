"""Deterministic loopback OpenAI Chat Completions test fixture, never a real model."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass
    def send_json(self,status,value):
        payload=json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
    def do_GET(self):
        if self.path.split("?")[0]=="/v1/models":
            self.send_json(200,{"object":"list","data":[{"id":"qa-mock","object":"model","owned_by":"qa"}]})
        else:
            self.send_json(404,{"error":{"message":"Unsupported mock endpoint"}})
    def do_POST(self):
        if self.path.split("?")[0]!="/v1/chat/completions":
            return self.send_json(404,{"error":{"message":"Unsupported mock endpoint"}})
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=2000000:
                raise ValueError("Invalid request size")
            body=json.loads(self.rfile.read(n))
            messages=body.get("messages",[])
            prompt=json.dumps(next((x.get("content","") for x in reversed(messages) if x.get("role")=="user"),""))
        except Exception:
            return self.send_json(400,{"error":{"message":"Invalid mock request"}})
        if "[QA_ERROR]" in prompt:
            return self.send_json(500,{"error":{"message":"Deterministic QA error","type":"server_error"}})
        if "[QA_SLOW]" in prompt:
            time.sleep(3)
        text="QA_MOCK_OK"
        if "[QA_SECOND]" in prompt:
            text="QA_MOCK_SECOND"
        base={"id":"chatcmpl-qa","created":1,"model":"qa-mock"}
        if not body.get("stream"):
            return self.send_json(200,{**base,"object":"chat.completion","choices":[{"index":0,"message":{"role":"assistant","content":text},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":3,"total_tokens":13}})
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.send_header("Cache-Control","no-cache")
        self.end_headers()
        try:
            for delta,finish in [({"role":"assistant","content":""},None),({"content":text},None),({}, "stop")]:
                event={**base,"object":"chat.completion.chunk","choices":[{"index":0,"delta":delta,"finish_reason":finish}]}
                self.wfile.write(("data: "+json.dumps(event)+"\n\n").encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError,ConnectionResetError):
            pass

def start_mock(project,home):
    spec=project.get("mock_provider")
    if not spec:
        return None
    port=int(spec.get("port",8791))
    server=ThreadingHTTPServer(("127.0.0.1",port),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        # Trusted configuration only. Write fixture model config into ephemeral HOME.
        for relative,contents in spec.get("home_files",{}).items():
            path=(home/relative).resolve()
            if not path.is_relative_to(home.resolve()):
                raise ValueError("Mock fixture path escapes temporary home")
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(contents)
    except Exception:
        server.shutdown(); server.server_close()
        raise
    return server
