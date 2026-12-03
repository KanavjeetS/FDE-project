"""Mock ERPNext endpoint for the spike: logs every request it receives as one JSON line."""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

LOG = sys.argv[1] if len(sys.argv) > 1 else "/home/claude/p2p-spike/erpnext_requests.jsonl"
FAIL = "--fail" in sys.argv


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode()
        with open(LOG, "a") as fh:
            fh.write(json.dumps({"path": self.path,
                                 "auth": self.headers.get("Authorization"),
                                 "body": json.loads(raw or "null")}) + "\n")
        self.send_response(500 if FAIL else 200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"message": "ok"}')

    def log_message(self, *args):
        pass


HTTPServer(("127.0.0.1", 8765), Handler).serve_forever()
