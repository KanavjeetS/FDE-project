"""The container transport for operator commands (exec_transport.py), with a scripted runner.

The rules under test: the auth value is never on the command line (it travels in the environment,
named by `-e NAME`); the request goes to the named container with the site as Host; a failed or
unreadable reply is a ConnectError naming no detail; the two settings are both set or both empty.
"""

from __future__ import annotations

import base64
import json
import subprocess
from typing import Any

import httpx
import pytest

from ct_actions.config import ConfigError
from ct_actions.erp import ErpClient
from ct_actions.exec_transport import (
    AUTH_ENV,
    ExecTransport,
    exec_transport_from_env,
)

KEY = "k-not-a-real-key"
SECRET = "s-not-a-real-secret"  # noqa: S105 - a test value, not a secret
DOC = json.dumps(
    {"data": {"name": "ACC-PINV-2026-00001", "modified": "2026-01-01 00:00:00", "on_hold": 1}}
).encode()


class Runner:
    """Records each call and answers with a scripted reply."""

    def __init__(
        self,
        status: int = 200,
        body: bytes = DOC,
        rc: int = 0,
        stdout: str | None = None,
        raises: BaseException | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._status = status
        self._body = body
        self._rc = rc
        self._stdout = stdout
        self._raises = raises

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append({"argv": argv, **kwargs})
        if self._raises is not None:
            raise self._raises
        out = self._stdout
        if out is None:
            body = base64.b64encode(self._body).decode()
            out = json.dumps({"status": self._status, "body": body})
        return subprocess.CompletedProcess(argv, self._rc, stdout=out, stderr="")


def _client(runner: Runner) -> ErpClient:
    transport = ExecTransport("ct-backend-1", "learner1.localhost", runner=runner)
    return ErpClient("http://learner1.localhost:8080", KEY, SECRET, transport=transport)


def test_the_request_reaches_the_named_container_with_the_site_as_host() -> None:
    runner = Runner()
    with _client(runner) as erp:
        doc = erp.get_doc("Purchase Invoice", "ACC-PINV-2026-00001")
    assert doc.data.get("on_hold") == 1
    call = runner.calls[0]
    argv = call["argv"]
    assert argv[:6] == ["docker", "exec", "-i", "-e", AUTH_ENV, "ct-backend-1"]
    envelope = json.loads(call["input"])
    assert envelope["site"] == "learner1.localhost"
    assert envelope["method"] == "GET"
    assert envelope["path"].startswith("/api/resource/Purchase%20Invoice/")


def test_the_auth_value_is_in_the_environment_and_never_on_the_command_line() -> None:
    runner = Runner()
    with _client(runner) as erp:
        erp.get_doc("Purchase Invoice", "ACC-PINV-2026-00001")
    call = runner.calls[0]
    assert call["env"][AUTH_ENV] == f"token {KEY}:{SECRET}"
    flat = " ".join(call["argv"]) + call["input"]
    assert KEY not in flat
    assert SECRET not in flat
    assert "authorization" not in {k.lower() for k in json.loads(call["input"])["headers"]}


@pytest.mark.parametrize(
    "runner",
    [
        Runner(rc=1),
        Runner(stdout="not json"),
        Runner(stdout=""),
        Runner(stdout='{"status": 200}'),
        Runner(raises=OSError("docker missing")),
        Runner(raises=subprocess.TimeoutExpired(["docker"], 1)),
    ],
)
def test_a_failed_or_unreadable_reply_is_a_connect_error_with_no_detail(runner: Runner) -> None:
    transport = ExecTransport("ct-backend-1", "learner1.localhost", runner=runner)
    request = httpx.Request("GET", "http://learner1.localhost:8080/api/method/ping")
    with pytest.raises(httpx.ConnectError) as info:
        transport.handle_request(request)
    text = str(info.value)
    assert "docker missing" not in text
    assert text in {"the ERPNext call did not complete", "the ERPNext reply was unreadable"}


def test_an_erpnext_error_status_is_passed_through() -> None:
    runner = Runner(status=404, body=b'{"exc_type": "DoesNotExistError"}')
    transport = ExecTransport("ct-backend-1", "learner1.localhost", runner=runner)
    request = httpx.Request("GET", "http://learner1.localhost:8080/api/resource/X/Y")
    assert transport.handle_request(request).status_code == 404


@pytest.mark.parametrize("bad", ["-rm", "", "a b", "x;y", "../c"])
def test_a_name_that_could_be_an_option_or_a_path_is_refused(bad: str) -> None:
    with pytest.raises(ConfigError):
        ExecTransport(bad, "learner1.localhost", runner=Runner())
    with pytest.raises(ConfigError):
        ExecTransport("ct-backend-1", bad, runner=Runner())


def test_both_settings_empty_means_no_transport() -> None:
    assert exec_transport_from_env({}) is None
    assert exec_transport_from_env({"ERPNEXT_EXEC_CONTAINER": "", "ERPNEXT_EXEC_SITE": " "}) is None


def test_both_settings_set_give_the_transport() -> None:
    transport = exec_transport_from_env(
        {"ERPNEXT_EXEC_CONTAINER": "ct-backend-1", "ERPNEXT_EXEC_SITE": "learner1.localhost"}
    )
    assert isinstance(transport, ExecTransport)
    assert "learner1.localhost" in repr(transport)


@pytest.mark.parametrize(
    "env",
    [{"ERPNEXT_EXEC_CONTAINER": "ct-backend-1"}, {"ERPNEXT_EXEC_SITE": "learner1.localhost"}],
)
def test_only_one_setting_is_a_configuration_error(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        exec_transport_from_env(env)
