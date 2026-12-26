"""Task 8.8: the entry point `python -m ct_knowledge` (PHASE_8_PLAN D6, D11, W0 wiring).

Offline: the server runner is injected, so no port is bound and no Keycloak is contacted.
"""

from __future__ import annotations

import json
from typing import Any

import kl_mcp_support as support
import pytest

from ct_knowledge import __main__ as entry
from ct_knowledge.answer import ConfigError
from ct_knowledge.audit import MemoryAuditSink

ISSUER_DEFAULT = "http://localhost:8180/auth/realms/openfoundry"


def test_defaults_bind_the_documented_port_and_issuer() -> None:
    config = entry.server_config({})
    assert config.host == "127.0.0.1"
    assert config.port == 8765
    assert config.issuer == ISSUER_DEFAULT
    assert config.jwks_url == ISSUER_DEFAULT + "/protocol/openid-connect/certs"


def test_port_and_issuer_come_from_the_environment() -> None:
    config = entry.server_config(
        {
            "KL_MCP_PORT": "9123",
            "KL_OIDC_ISSUER": "https://idp.example.test/realms/x",
            "KL_JWKS_URL": "https://idp.example.test/realms/x/keys",
        }
    )
    assert config.port == 9123
    assert config.issuer == "https://idp.example.test/realms/x"
    assert config.jwks_url == "https://idp.example.test/realms/x/keys"


def test_keycloak_port_and_realm_build_the_default_issuer() -> None:
    config = entry.server_config({"KEYCLOAK_PORT": "9999", "KEYCLOAK_REALM": "other"})
    assert config.issuer == "http://localhost:9999/auth/realms/other"


@pytest.mark.parametrize("value", ["abc", "0", "70000", "-1"])
def test_a_bad_port_is_refused_with_a_clear_error(value: str) -> None:
    with pytest.raises(ConfigError, match="KL_MCP_PORT"):
        entry.server_config({"KL_MCP_PORT": value})


def test_fetch_jwks_reads_the_realm_keys_and_refuses_other_schemes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Reply:
        def __enter__(self) -> Reply:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"keys": [{"kid": "k1", "kty": "RSA"}]}).encode()

    seen: list[str] = []

    def fake_urlopen(url: str, timeout: float = 0) -> Reply:
        seen.append(url)
        return Reply()

    monkeypatch.setattr(entry.urllib.request, "urlopen", fake_urlopen)
    assert entry.fetch_jwks("http://localhost:8180/x/certs") == {
        "keys": [{"kid": "k1", "kty": "RSA"}]
    }
    assert seen == ["http://localhost:8180/x/certs"]
    with pytest.raises(ValueError, match="scheme"):
        entry.fetch_jwks("file:///etc/passwd")


def test_main_serves_the_app_on_loopback_with_the_configured_port() -> None:
    captured: dict[str, Any] = {}

    def fake_serve(app: Any, **kwargs: Any) -> None:
        captured["app"] = app
        captured.update(kwargs)

    status = entry.main(
        {"KL_MCP_PORT": "8766"},
        serve=fake_serve,
        backend_factory=lambda env: support.FakeBackend(),
        sink=MemoryAuditSink(),
    )
    assert status == 0
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8766
    assert captured["access_log"] is False
    assert callable(captured["app"])


def test_main_refuses_to_start_with_an_llm_mode_it_cannot_run() -> None:
    called: list[bool] = []

    def fake_serve(app: Any, **kwargs: Any) -> None:
        called.append(True)

    with pytest.raises(ConfigError, match="extractive"):
        entry.main(
            {"KL_LLM": "anthropic"},
            serve=fake_serve,
            backend_factory=lambda env: support.FakeBackend(),
            sink=MemoryAuditSink(),
        )
    assert called == []


def test_main_without_a_backend_says_what_is_missing() -> None:
    def no_backend(env: Any) -> Any:
        raise ConfigError("retrieval backend is not configured: run make kl-ingest first")

    with pytest.raises(ConfigError, match="kl-ingest"):
        entry.main(
            {}, serve=lambda app, **kwargs: None, backend_factory=no_backend, sink=MemoryAuditSink()
        )


def test_opt_in_pool_is_closed_even_when_server_runner_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = []

    class Pool:
        def __enter__(self) -> Any:
            events.append("open")
            return self

        def __exit__(self, *args: Any) -> None:
            events.append("close")

        def connection(self) -> Any:
            raise AssertionError("building a lazy server must not open a DB connection")

    pool = Pool()

    def backend(env: Any, *, connect: Any) -> Any:
        assert connect == pool.connection
        events.append("backend")
        return support.FakeBackend()

    def serve(*args: Any, **kwargs: Any) -> None:
        events.append("serve")
        raise RuntimeError("fixture shutdown")

    monkeypatch.setattr(entry, "make_reader_pool", lambda env: pool)
    monkeypatch.setattr(entry, "open_backend", backend)
    with pytest.raises(RuntimeError, match="fixture shutdown"):
        entry.main({"KL_READER_POOL_SIZE": "1"}, serve=serve, sink=MemoryAuditSink())
    assert events == ["open", "backend", "serve", "close"]
