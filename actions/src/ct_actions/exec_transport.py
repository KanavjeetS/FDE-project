"""An httpx transport that reaches an ERPNext site from inside its backend container.

On the dev stack the frontend proxy on ERPNEXT_URL pins every request to the default site, so a
learner site (learner1.localhost) is reachable only on the backend container's own port 8000, with
the Host header set to the site. This transport runs each request there with `docker exec`, the way
the Gate 5 and Gate 6 suites do (tests/gate5/gate5_support.py).

Secrets stay off every command line: the Authorization value travels as an environment variable of
the docker client (named with `-e NAME`, value from the environment) and the request body on stdin.
Errors name no detail. Used by operator commands only (make reconcile-holds), never by the worker.

Settings (names only, values from .env):
  ERPNEXT_EXEC_CONTAINER  the backend container, e.g. ct-backend-1
  ERPNEXT_EXEC_SITE       the site to reach, e.g. learner1.localhost
Both empty: the caller talks to ERPNEXT_URL directly. One without the other is a configuration
error.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping
from typing import Final

import httpx

from ct_actions.config import ConfigError

CONTAINER_VAR: Final = "ERPNEXT_EXEC_CONTAINER"
SITE_VAR: Final = "ERPNEXT_EXEC_SITE"
AUTH_ENV: Final = "CT_ERP_EXEC_AUTH"

# Docker container names and site names: letters, digits, dot, dash, underscore; no leading dash.
_NAME: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# Headers never forwarded: the auth value goes out of band, the rest is set by urllib itself.
_NOT_FORWARDED: Final[frozenset[str]] = frozenset(
    {"authorization", "host", "content-length", "accept-encoding", "connection", "user-agent"}
)

# Runs inside the backend container: one request to 127.0.0.1:8000 with the site as Host.
_PROBE: Final = (
    "import base64, json, os, sys, urllib.error, urllib.request\n"
    "env = json.loads(sys.stdin.read())\n"
    "data = base64.b64decode(env['body']) if env['body'] else None\n"
    "req = urllib.request.Request('http://127.0.0.1:8000' + env['path'], data=data,"
    " method=env['method'])\n"
    "for key, value in env['headers'].items():\n"
    "    req.add_header(key, value)\n"
    "auth = os.environ.get('CT_ERP_EXEC_AUTH', '')\n"
    "if auth:\n"
    "    req.add_header('Authorization', auth)\n"
    "req.add_header('Host', env['site'])\n"
    "try:\n"
    "    resp = urllib.request.urlopen(req, timeout=25)\n"
    "    status, body = resp.status, resp.read()\n"
    "except urllib.error.HTTPError as exc:\n"
    "    status, body = exc.code, exc.read()\n"
    "sys.stdout.write(json.dumps({'status': status, 'body': base64.b64encode(body).decode()}))\n"
)

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class ExecTransport(httpx.BaseTransport):
    """Sends each request to ERPNext inside the backend container, with the site as Host."""

    def __init__(
        self,
        container: str,
        site: str,
        *,
        timeout: float = 60.0,
        runner: Runner = subprocess.run,
    ) -> None:
        for label, value in (("container", container), ("site", site)):
            if not _NAME.match(value):
                raise ConfigError(f"the ERPNext exec {label} name is not valid")
        self._container = container
        self._site = site
        self._timeout = timeout
        self._run = runner

    def __repr__(self) -> str:
        return f"ExecTransport(container={self._container!r}, site={self._site!r})"

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in _NOT_FORWARDED
        }
        envelope = {
            "method": request.method,
            "path": request.url.raw_path.decode("ascii"),
            "headers": headers,
            "site": self._site,
            "body": base64.b64encode(request.content).decode("ascii"),
        }
        env = {**os.environ, AUTH_ENV: request.headers.get("authorization", "")}
        argv = ["docker", "exec", "-i", "-e", AUTH_ENV, self._container, "python3", "-c", _PROBE]
        try:
            done = self._run(  # fixed argv; the auth value travels in the environment
                argv,
                input=json.dumps(envelope),
                capture_output=True,
                text=True,
                check=False,
                env=env,
                timeout=self._timeout,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise httpx.ConnectError("the ERPNext call did not complete") from None
        if done.returncode != 0:
            raise httpx.ConnectError("the ERPNext call did not complete")
        try:
            reply = json.loads(done.stdout.strip().splitlines()[-1])
            body = base64.b64decode(reply["body"])
            status = int(reply["status"])
        except (ValueError, KeyError, IndexError, TypeError):
            raise httpx.ConnectError("the ERPNext reply was unreadable") from None
        return httpx.Response(
            status, headers={"content-type": "application/json"}, content=body, request=request
        )


def exec_transport_from_env(environ: Mapping[str, str] | None = None) -> ExecTransport | None:
    """The transport named by ERPNEXT_EXEC_CONTAINER and ERPNEXT_EXEC_SITE, or None when both are
    empty. Raises ConfigError when only one is set."""
    env: Mapping[str, str] = os.environ if environ is None else environ
    container = env.get(CONTAINER_VAR, "").strip()
    site = env.get(SITE_VAR, "").strip()
    if not container and not site:
        return None
    if not container or not site:
        raise ConfigError(f"set both {CONTAINER_VAR} and {SITE_VAR}, or neither")
    return ExecTransport(container, site)
