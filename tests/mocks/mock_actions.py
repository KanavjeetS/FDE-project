"""Mock action service for the local Phase 2 stack (tasks 2.14-2.15, spec section 4).

open-foundry posts one webhook per action to ``/actions/{ActionType}``. This server answers with the
contract of spec 4.1, which the Phase 5 ``actions/`` service will also honour. It records every
``/actions/*`` request, without the bearer token, and answers according to a mode that tests switch
through the ``/_test`` control endpoints (bearer required, not part of the contract).

Run standalone. The token comes from the environment, never from the command line:
    ACTIONS_TOKEN=... python mock_actions.py --host 127.0.0.1 --port 8099
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal, cast
from urllib.parse import urlsplit

ACTION_TYPES: frozenset[str] = frozenset(
    {
        "HoldInvoice",
        "ReleaseInvoice",
        "RaisePurchaseOrder",
        "ApprovePurchaseOrder",
        "OpenSupplierQuery",
    }
)
CONTRACT_VERSION = 1
MAX_BODY_BYTES = 64 * 1024
# Bodies up to this size are read even when refused, so the client does not see a reset.
MAX_DRAIN_BYTES = 1024 * 1024
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8099
TOKEN_ENV = "ACTIONS_TOKEN"  # noqa: S105 (an environment variable name, not a secret)

Mode = Literal["accept", "refuse", "fail"]
Outcome = Literal["accepted", "duplicate", "reused", "refused", "failed"]
Reply = tuple[int, dict[str, Any] | None]


class MockActionsState:
    """Mode, recorded requests and dedupe memory. Every method is safe across handler threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._mode: Mode = "accept"
        self._requests: list[dict[str, Any]] = []
        self._seen: dict[str, str] = {}
        self._seq = 0

    @property
    def mode(self) -> Mode:
        with self._lock:
            return self._mode

    def set_mode(self, mode: Mode) -> None:
        with self._lock:
            self._mode = mode

    def next_seq(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def record(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self._requests.append(entry)

    def requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(entry) for entry in self._requests]

    def clear(self) -> None:
        """Forget recorded requests and the dedupe memory. The seq counter keeps counting."""
        with self._lock:
            self._requests.clear()
            self._seen.clear()

    def decide(self, of_action_id: str, digest: str) -> Outcome:
        """Dedupe first, then the mode. Only an accepted id is remembered."""
        with self._lock:
            known = self._seen.get(of_action_id)
            if known is not None:
                return "duplicate" if known == digest else "reused"
            if self._mode == "refuse":
                return "refused"
            if self._mode == "fail":
                return "failed"
            self._seen[of_action_id] = digest
            return "accepted"


class MockActionsServer(ThreadingHTTPServer):
    """HTTP server holding the expected bearer token and the shared state."""

    daemon_threads = True

    def __init__(self, address: tuple[str, int], token: str) -> None:
        super().__init__(address, _Handler)
        self.token = token
        self.state = MockActionsState()


def _refused(status: int, reason_code: str) -> Reply:
    return status, {"status": "refused", "reason_code": reason_code}


def _invalid(field: str) -> Reply:
    return 422, {"status": "refused", "reason_code": "INVALID_REQUEST", "field": field}


def _parse_object(raw: bytes) -> dict[str, Any] | None:
    try:
        parsed: object = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _non_blank(value: object) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _invalid_field(payload: dict[str, Any], action_type: str, key: str | None) -> str | None:
    """Name the first field that breaks spec 4.1, or None when the request is well formed."""
    of_action_id = payload.get("of_action_id")
    if not isinstance(of_action_id, str) or ID_PATTERN.fullmatch(of_action_id) is None:
        return "of_action_id"
    if payload.get("action_type") != action_type:
        return "action_type"
    if not _non_blank(payload.get("actor_id")):
        return "actor_id"
    if not _non_blank(payload.get("target_key")):
        return "target_key"
    version = payload.get("contract_version")
    if type(version) is not int or version != CONTRACT_VERSION:
        return "contract_version"
    if key != of_action_id:
        return "Idempotency-Key"
    return None


def _as_mode(value: object) -> Mode | None:
    if value == "accept":
        return "accept"
    if value == "refuse":
        return "refuse"
    if value == "fail":
        return "fail"
    return None


class _Handler(BaseHTTPRequestHandler):
    _status: int | None = None
    _seq: int | None = None

    def _srv(self) -> MockActionsServer:
        return cast(MockActionsServer, self.server)

    def send_response(self, code: int, message: str | None = None) -> None:
        self._status = code
        super().send_response(code, message)

    def log_message(self, format: str, *args: Any) -> None:
        """One line per request: seq, method, path, status. Never headers or body."""
        seq = "-" if self._seq is None else str(self._seq)
        print(f"{seq} {self.command} {self.path} {self._status}", flush=True)

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PUT(self) -> None:
        self._route("PUT")

    def do_DELETE(self) -> None:
        self._route("DELETE")

    def _route(self, method: str) -> None:
        declared, raw = self._read_request_body()
        path = urlsplit(self.path).path
        if path.startswith("/actions/"):
            self._handle_action(method, path, declared, raw)
        elif path == "/health" and method == "GET":
            self._send_json(200, {"status": "ok"})
        elif path == "/_test/requests" and method in {"GET", "DELETE"}:
            self._handle_requests(method)
        elif path == "/_test/mode" and method == "PUT":
            self._handle_mode(declared, raw)
        else:
            self._send_json(404, {"status": "refused", "reason_code": "NOT_FOUND"})

    def _read_request_body(self) -> tuple[int, bytes]:
        """Return (declared length, bytes read). A length of -1 means malformed."""
        try:
            declared = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return -1, b""
        if declared < 0:
            return -1, b""
        if declared > MAX_DRAIN_BYTES:
            self.close_connection = True
            return declared, b""
        return declared, self.rfile.read(declared)

    def _bearer_ok(self) -> bool:
        scheme, _, supplied = (self.headers.get("Authorization") or "").partition(" ")
        if scheme != "Bearer":
            return False
        expected = self._srv().token
        return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))

    def _handle_action(self, method: str, path: str, declared: int, raw: bytes) -> None:
        srv = self._srv()
        seq = srv.state.next_seq()
        self._seq = seq
        entry: dict[str, Any] = {
            "seq": seq,
            "received_at": datetime.now(UTC).isoformat(),
            "path": path,
            "action_type": path.removeprefix("/actions/"),
            "auth_ok": self._bearer_ok(),
            "idempotency_key": self.headers.get("Idempotency-Key"),
            "header_names": sorted({name.lower() for name in self.headers}),
            "content_type": self.headers.get("Content-Type"),
            "raw_body": "",
            "body": None,
            "status": 0,
            "duplicate": False,
        }
        status, payload = self._decide_action(method, declared, raw, entry)
        entry["status"] = status
        srv.state.record(entry)
        self._send_json(status, payload)

    def _decide_action(
        self, method: str, declared: int, raw: bytes, entry: dict[str, Any]
    ) -> Reply:
        """Apply spec 4.1 in order: method, token, type, media type, size, body, fields, dedupe."""
        action_type: str = entry["action_type"]
        if method != "POST":
            return _refused(405, "METHOD_NOT_ALLOWED")
        if not entry["auth_ok"]:
            return _refused(401, "UNAUTHENTICATED")
        if action_type not in ACTION_TYPES:
            return _refused(404, "UNKNOWN_ACTION_TYPE")
        media_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            return _refused(415, "UNSUPPORTED_MEDIA_TYPE")
        if declared > MAX_BODY_BYTES:
            self.close_connection = True
            return _refused(413, "PAYLOAD_TOO_LARGE")
        if declared < 0:
            return _invalid("Content-Length")
        entry["raw_body"] = raw.decode("utf-8", errors="replace")
        payload = _parse_object(raw)
        if payload is None:
            return _invalid("body")
        entry["body"] = payload
        field = _invalid_field(payload, action_type, self.headers.get("Idempotency-Key"))
        if field is not None:
            return _invalid(field)
        of_action_id: str = payload["of_action_id"]
        outcome = self._srv().state.decide(of_action_id, hashlib.sha256(raw).hexdigest())
        if outcome == "duplicate":
            entry["duplicate"] = True
            return 200, {"status": "accepted", "of_action_id": of_action_id, "duplicate": True}
        if outcome == "accepted":
            return 202, {"status": "accepted", "of_action_id": of_action_id, "duplicate": False}
        if outcome == "reused":
            return _refused(409, "ID_REUSED")
        if outcome == "refused":
            return _refused(409, "REFUSED_BY_TEST")
        return 503, {"status": "error", "reason_code": "TEST_FAILURE"}

    def _handle_requests(self, method: str) -> None:
        if not self._bearer_ok():
            self._send_json(*_refused(401, "UNAUTHENTICATED"))
            return
        if method == "DELETE":
            self._srv().state.clear()
            self._send_json(204, None)
            return
        self._send_json(200, {"requests": self._srv().state.requests()})

    def _handle_mode(self, declared: int, raw: bytes) -> None:
        if not self._bearer_ok():
            self._send_json(*_refused(401, "UNAUTHENTICATED"))
            return
        payload = _parse_object(raw) if 0 <= declared <= MAX_DRAIN_BYTES else None
        mode = _as_mode(payload.get("mode")) if payload is not None else None
        if mode is None:
            self._send_json(*_invalid("mode"))
            return
        self._srv().state.set_mode(mode)
        self._send_json(204, None)

    def _send_json(self, status: int, payload: dict[str, Any] | None) -> None:
        data = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        if data:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mock action service (spec 4.1). ACTIONS_TOKEN must be set in the environment."
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="bind address")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="TCP port")
    args = parser.parse_args(argv)
    token = os.environ.get(TOKEN_ENV, "")
    if not token:
        print(f"{TOKEN_ENV} is not set", file=sys.stderr)
        return 2
    server = MockActionsServer((args.host, args.port), token)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
