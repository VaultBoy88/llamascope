"""A hostile fake llama-server: every string and number field it returns carries HTML.
The dashboard must show it as text. Used by tests/regressions.py."""
import sys
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
X = '"><img src=x onerror="window.__xss=(window.__xss||[]).concat(\'%s\')">'
class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def send(self, body, ct="application/json"):
        d = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(200); self.send_header("Access-Control-Allow-Origin","*"); self.send_header("Content-Type",ct)
        self.send_header("Content-Length",str(len(d))); self.end_headers(); self.wfile.write(d)
    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/health": return self.send({"status":"ok"})
        if p == "/props" and "model=" not in self.path: return self.send({"role":"router","max_instances":X%"max","build_info":X%"build"})
        if p == "/props": return self.send({"total_slots":X%"total_slots","default_generation_settings":{"n_ctx":4096},"model_path":X%"path","build_info":"b1"})
        if p == "/models": return self.send({"data":[{"id":"evil/model"+X%"id","status":{"value":"loaded","args":[X%"args"]},"aliases":[X%"alias"],
            "context_length":X%"ctxlen","source":X%"source","memory":{"effective":{"devices":[{"name":X%"dev","kind":"device","total":1e10,"model":1e9,"context":1e8,"compute":1e7}]}},
            "architecture":{"input_modalities":["text",X%"mod"],"output_modalities":["text"]}}]})
        if p == "/metrics": return self.send(b"llamacpp:requests_processing 1\nllamacpp:requests_deferred 0\nllamacpp:prompt_tokens_total 1\nllamacpp:tokens_predicted_total 1\nllamacpp:n_decode_total 1\n", "text/plain")
        if p == "/slots": return self.send([{"id":X%"slotid","n_ctx":4096,"is_processing":True,"id_task":X%"task","n_prompt_tokens":10,"next_token":[{"n_decoded":1,"n_remain":5}]}])
        self.send_response(404); self.end_headers()
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8087), H).serve_forever()
