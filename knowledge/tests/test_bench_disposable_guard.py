"""Bench preconditions are verified before any write, local login or evidence replacement."""

from __future__ import annotations

import json
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from ct_knowledge.bench import report, safety

DB = "ct_bench_fixture"


@pytest.mark.parametrize(
    "options",
    [
        {"PG_DB": "controltower"},
        {"PG_HOST": "db.company.test"},
        {"PG_HOST": "127.0.0.1,other"},
        {"PGSERVICE": "other"},
        {"PGHOSTADDR": "10.0.0.2"},
        {"KL_OIDC_ISSUER": "https://id.example.org"},
        {"KL_JWKS_URL": "http://user@localhost/keys"},
    ],
)
def test_remote_or_ambiguous_target_never_opens_a_connection(monkeypatch, options, tmp_path):
    monkeypatch.setattr(report, "BUILD_DIR", tmp_path)
    monkeypatch.setattr(report, "dataplane_settings", lambda: {"PG_DB": DB, **options})
    monkeypatch.setattr(report, "connect", lambda *a: pytest.fail("should not open a database"))
    monkeypatch.setattr(report, "load_questions", lambda: pytest.fail("should not read fixtures"))
    with pytest.raises(ValueError):
        report.main(["--disposable-db", DB, "--run-id", "a" * 32])


def test_no_cli_opt_in_precedes_even_reading_settings(monkeypatch):
    monkeypatch.setattr(
        report, "dataplane_settings", lambda: pytest.fail("settings unexpectedly read")
    )
    with pytest.raises(SystemExit) as exc:
        report.main([])
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "database,ip,ok",
    [
        (DB, "127.0.0.1", True),
        (DB, "::1", True),
        ("controltower", "127.0.0.1", False),
        (DB, "10.0.0.4", False),
        (DB, None, False),
    ],
)
def test_verify_actual_connected_identity_and_no_mutation(database, ip, ok):
    class Connection:
        def transaction(self):
            return nullcontext()

        def cursor(self):
            return nullcontext(self)

        def execute(self, query):
            assert query.startswith("SELECT current_database()")

        def fetchone(self):
            return database, ip, "17.12"

    c = Connection()
    if ok:
        assert safety.verify_connected_fixture(c, DB) == "17.12"
    else:
        with pytest.raises(ValueError):
            safety.verify_connected_fixture(c, DB)


def test_local_identity_endpoint_does_not_forward_credentials_or_use_proxy(monkeypatch):
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/unexpected")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"keys": []}).encode())

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
            base = f"http://127.0.0.1:{server.server_port}"
            assert safety.local_json(base + "/keys") == {"keys": []}
            with pytest.raises(RuntimeError, match="HTTP 302"):
                safety.local_json(base + "/redirect")
            assert paths == ["/keys", "/redirect"]
        finally:
            server.shutdown()
            worker.join(timeout=3)


def test_incomplete_restart_invalidates_old_result_and_hash_detects_mixed_files(tmp_path):
    from ct_knowledge.bench import receipts

    binding = {"git_tree": "fixture", "questions_sha256": "a"}
    first = receipts.begin_run(tmp_path, "a" * 32)
    receipts.complete_run(tmp_path, first, binding, '{"n":10}', "first")
    assert receipts.read_complete(tmp_path, first, binding) == {"n": 10}
    second = receipts.begin_run(tmp_path, "b" * 32)
    with pytest.raises(ValueError, match="did not complete"):
        receipts.read_complete(tmp_path, second, binding)
    with pytest.raises(ValueError, match="superseded"):
        receipts.complete_run(tmp_path, first, binding, "{}", "old")
    receipts.complete_run(tmp_path, second, binding, '{"n":11}', "second")
    with pytest.raises(ValueError, match="wrong invocation"):
        receipts.read_complete(tmp_path, first, binding)
    with pytest.raises(ValueError, match="revision"):
        receipts.read_complete(tmp_path, second, {**binding, "git_tree": "other"})
    (tmp_path / "report.md").write_text("stale")
    with pytest.raises(ValueError, match="hashes"):
        receipts.read_complete(tmp_path, second, binding)


def test_rejected_preflight_and_duplicate_ids_invalidate_a_previous_success(tmp_path, monkeypatch):
    from ct_knowledge.bench import receipts

    binding = {"source": "test"}
    a, b = "a" * 32, "b" * 32
    receipts.begin_run(tmp_path, a)
    receipts.complete_run(tmp_path, a, binding, "{}", "old")
    monkeypatch.setattr(report, "BUILD_DIR", tmp_path)
    monkeypatch.setattr(report, "dataplane_settings", lambda: {"PG_DB": "not_a_fixture"})
    with pytest.raises(ValueError, match="dedicated"):
        report.main(["--disposable-db", DB, "--run-id", b])
    for expected in (a, b):
        with pytest.raises(ValueError, match="did not complete"):
            receipts.read_complete(tmp_path, expected, binding)
    with pytest.raises(ValueError, match="already used"):
        receipts.begin_run(tmp_path, a)


def test_actual_git_and_corpus_binding_detects_nonsecret_drift(tmp_path):
    import shutil
    import subprocess

    from ct_knowledge.bench import provenance

    git = shutil.which("git")
    assert git
    source = tmp_path / "repo"
    source.mkdir()
    corpus = tmp_path / "fixture"
    corpus.mkdir()
    for name, data in (
        ("questions.jsonl", "one"),
        ("acl.jsonl", "buyer"),
        ("document.txt", "bill"),
    ):
        (corpus / name).write_text(data)

    def call(*args):
        return subprocess.run(  # noqa: S603 -- fixed commands in temporary local Git repo
            [git, "-C", str(source), *args], capture_output=True, check=True, text=True
        )

    call("init", "-q")
    (source / "source.py").write_text("a=1")
    call("add", "source.py")
    call(
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "fixture",
    )

    def capture(**settings):
        return provenance.bind(settings, root=source, workload=corpus)

    before = capture()
    assert capture(PG_APP_PASSWORD=str(id(source))) == before
    assert capture(KL_READER_POOL_SIZE="2")["config_sha256"] != before["config_sha256"]
    (corpus / "document.txt").write_text("changed")
    assert capture()["corpus_sha256"] != before["corpus_sha256"]
    (source / "source.py").write_text("a=2")
    with pytest.raises(ValueError, match="clean"):
        capture()
    call("add", "source.py")
    call(
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "next",
    )
    assert capture()["git_tree"] != before["git_tree"]
