"""Developer transport policy: no sensitive operations occur when the boundary refuses."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from webapi_support import FakeConn, FakePool, LoopbackClient, make_settings

from ct_webapi.app import create_app
from ct_webapi.config import ConfigError, Settings


@pytest.mark.parametrize(
    ("host", "peer", "headers"),
    [
        ("demo.example", "127.0.0.1", {}),
        ("localhost", "192.0.2.4", {}),
        ("localhost", "127.0.0.1", {"Origin": "https://outside.example"}),
        ("localhost", "127.0.0.1", {"X-Forwarded-For": "127.0.0.1"}),
        ("localhost", "127.0.0.1", {"Forwarded": "for=127.0.0.1"}),
        ("localhost", "127.0.0.1", {"Sec-Fetch-Site": "cross-site"}),
        ("localhost", "127.0.0.1", {"Sec-Fetch-Mode": "cors"}),
    ],
)
def test_disallowed_request_never_mints_or_writes(
    host: str, peer: str, headers: dict[str, str]
) -> None:
    connection = FakeConn({})
    app = create_app(make_settings(), pool=FakePool(connection))
    client = TestClient(app, base_url=f"http://{host}", client=(peer, 52000))
    for route in ["/api/session", "/api/triage", "/api/admin/clock"]:
        response = client.post(route, headers=headers, json={"user_code": "maya.demo"})
        assert response.status_code == 403
        assert response.json() == {"reason_code": "LOCAL_DEVELOPMENT_ONLY"}
        assert "set-cookie" not in response.headers
        assert not connection.calls


def test_same_origin_loopback_and_duplicate_origin() -> None:
    app = create_app(make_settings(), pool=FakePool(FakeConn({})))
    client = LoopbackClient(app)
    assert client.get("/health", headers={"Origin": "http://127.0.0.1"}).status_code == 200
    assert client.get("/health", headers=[("Origin", "http://127.0.0.1")] * 2).status_code == 403
    ipv6 = TestClient(app, base_url="http://[::1]:8020", client=("::1", 54000))
    assert ipv6.get("/health").status_code == 200


def test_nonlocal_or_unknown_deployment_refused_before_secrets() -> None:
    for env in ("prod", "production", "staging", "unexpected"):
        with pytest.raises(ConfigError, match="must be local"):
            Settings.from_env({"WEBAPI_AUTH": "dev", "WEBAPI_DEPLOYMENT": env})
