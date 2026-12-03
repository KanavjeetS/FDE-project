"""Tests for the mock ERPNext endpoint (task 0.10): logging, --fail, port and log arguments."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from mock_erpnext import DEFAULT_LOG, DEFAULT_PORT, HOST, MockERPNextServer, make_server, parse_args


@pytest.fixture
def start_server(tmp_path: Path) -> Iterator[tuple[MockERPNextServer, Path]]:
    """Start a logging server on a free port in a background thread; yields (server, log file)."""
    log = tmp_path / "requests.jsonl"
    server = make_server(0, log)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, log
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _post(port: int, path: str, payload: dict[str, object]) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection(HOST, port, timeout=5)
    try:
        conn.request(
            "POST",
            path,
            body=json.dumps(payload),
            headers={"Content-Type": "application/json", "Authorization": "token key:secret"},
        )
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def test_post_is_logged_as_one_json_line_and_answered_200(
    start_server: tuple[MockERPNextServer, Path],
) -> None:
    server, log = start_server
    port = server.server_address[1]

    status, body = _post(port, "/api/resource/Purchase%20Invoice", {"dn": "INV-1"})

    assert status == 200
    assert json.loads(body) == {"message": "ok"}
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry == {
        "path": "/api/resource/Purchase%20Invoice",
        "auth": "token key:secret",
        "body": {"dn": "INV-1"},
    }


def test_fail_mode_answers_500_and_still_logs(tmp_path: Path) -> None:
    log = tmp_path / "failing.jsonl"
    server = make_server(0, log, fail=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _ = _post(server.server_address[1], "/api/resource/Payment%20Entry", {"amount": 10})
        assert status == 500
        assert json.loads(log.read_text(encoding="utf-8").splitlines()[0])["body"] == {"amount": 10}
    finally:
        server.shutdown()
        server.server_close()


def test_parse_args_defaults() -> None:
    args = parse_args([])
    assert args.port == DEFAULT_PORT
    assert args.log == DEFAULT_LOG
    assert args.fail is False


def test_parse_args_takes_port_log_and_fail() -> None:
    args = parse_args(["--log", "out/erp.jsonl", "--port", "9001", "--fail"])
    assert args.port == 9001
    assert args.log == Path("out/erp.jsonl")
    assert args.fail is True
