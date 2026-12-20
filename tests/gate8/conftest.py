"""Fixtures for the Gate 8 suite (Phase 8, task 8.11).

Live parts: the dev Postgres (the owner login for catalog and audit reads, the app login for the
reader role), the local Keycloak realm openfoundry (password grant for the ct-kl test users), and
the
knowledge MCP server. The server starts in this process on a free loopback port and stops when the
session ends, so a server already running on 8765 is never touched.

Settings come from the repo's .env (the `settings` fixture in tests/conftest.py). Passwords are read
by their env names from infra/keycloak/ct-test-users.json, kept in memory, and never printed. A
check
whose input is missing skips with the reason.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from ct_dataplane.db import connect
from ct_knowledge.__main__ import server_config
from ct_knowledge.bench.common import password_envs
from ct_knowledge.bench.latency import (
    McpClient,
    ServerThread,
    build_app_for,
    fetch_token,
    tool_payload,
)
from gate8.support import free_port


@dataclass
class Gateway:
    """The live MCP endpoint plus the sign-in for each test user (tokens cached per user).

    Every request opens its own loopback connection, so a refused or half-read reply in one test
    cannot leave a shared connection unusable for the next.
    """

    host: str
    port: int
    issuer: str
    values: dict[str, str]
    tokens: dict[str, str] = field(default_factory=dict)

    def post(
        self, token: str | None, payload: dict[str, Any], *, scheme: str = "Bearer"
    ) -> tuple[int, Any]:
        """One JSON-RPC message on a fresh connection. token None sends no Authorization header."""
        client = McpClient(self.host, self.port)
        try:
            return client.post(token, payload, scheme=scheme)
        finally:
            client.close()

    def token(self, username: str) -> str:
        if username not in self.tokens:
            env_name = password_envs()[username]
            password = self.values.get(env_name, "")
            if not password:
                pytest.skip(f"{env_name} is not set in .env, so {username} cannot sign in")
            self.tokens[username] = fetch_token(self.issuer, username, password)
        return self.tokens[username]

    def call(self, token: str | None, tool: str, arguments: dict[str, Any]) -> tuple[int, Any]:
        """One tools/call. token None sends no Authorization header."""
        return self.post(
            token,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            },
        )

    def payload(self, username: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """The JSON a tool returned for this user, or {} when the call was refused."""
        _, body = self.call(self.token(username), tool, arguments)
        return tool_payload(body)

    def ask(self, username: str, question: str) -> dict[str, Any]:
        return self.payload(username, "ask", {"question": question})


@pytest.fixture(scope="session")
def kl_values(settings: dict[str, str]) -> dict[str, str]:
    return dict(settings)


@pytest.fixture(scope="session")
def owner_conn(kl_values: dict[str, str]) -> Iterator[Any]:
    """The dev owner login: read-only catalog checks, the audit table, the ontology for SQL
    totals."""
    with connect(kl_values) as conn:
        yield conn


@pytest.fixture(scope="session")
def gateway(kl_values: dict[str, str]) -> Iterator[Gateway]:
    """The knowledge MCP server, started here on a free port and stopped at the end of the
    session."""
    app = build_app_for(kl_values)
    port = free_port()
    server = ServerThread(app, host="127.0.0.1", port=port)
    server.start()
    try:
        yield Gateway(
            host="127.0.0.1",
            port=port,
            issuer=server_config(kl_values).issuer,
            values=kl_values,
        )
    finally:
        server.stop()
