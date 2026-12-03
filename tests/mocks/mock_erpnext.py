"""Mock ERPNext write endpoint for tests (task 0.10, moved from spike/mock_erpnext.py).

Every POST is logged as one JSON line {"path", "auth", "body"}. With --fail it answers HTTP 500, so
the rollback path can be tested. Log path and port are arguments, not Linux paths (G7).

Run standalone:
    python mock_erpnext.py --log ./erpnext_requests.jsonl --port 8765 [--fail]
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import cast

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_LOG = Path("erpnext_requests.jsonl")


class MockERPNextServer(HTTPServer):
    """HTTP server that logs requests to ``log_path`` and optionally fails them."""

    def __init__(self, port: int, log_path: Path, fail: bool) -> None:
        super().__init__((HOST, port), _Handler)
        self.log_path = log_path
        self.fail = fail


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server = cast(MockERPNextServer, self.server)
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode("utf-8")
        entry = {
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "body": json.loads(raw or "null"),
        }
        with server.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

        status = 500 if server.fail else 200
        payload = b'{"message": "ok"}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        """Keep test output quiet; the JSON log is the record."""


def make_server(port: int, log_path: Path, fail: bool = False) -> MockERPNextServer:
    """Build (but do not start) a server. Pass port 0 to let the OS pick a free port."""
    return MockERPNextServer(port, log_path, fail)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mock ERPNext write endpoint (logs POSTs as JSON lines)."
    )
    parser.add_argument(
        "--log", type=Path, default=DEFAULT_LOG, help="JSON lines file to append to"
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="TCP port on 127.0.0.1")
    parser.add_argument("--fail", action="store_true", help="answer every POST with HTTP 500")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    server = make_server(args.port, args.log, args.fail)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
