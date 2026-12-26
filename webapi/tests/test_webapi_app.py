"""The application as a whole: every route of API_CONTRACT.md is mounted, the response headers of
/api, the health check, and the entry point (python -m ct_webapi serves 127.0.0.1 only)."""

from __future__ import annotations

from typing import Any

import pytest
from webapi_support import FakeConn, FakePool, make_settings
from webapi_support import LoopbackClient as TestClient

import ct_webapi.__main__ as entry
from ct_webapi.app import create_app

CONTRACT_ROUTES = {
    ("GET", "/api/users"),
    ("POST", "/api/session"),
    ("GET", "/api/session"),
    ("DELETE", "/api/session"),
    ("GET", "/api/inbox"),
    ("GET", "/api/inbox/{po_id}/exceptions"),
    ("GET", "/api/exceptions/{id}"),
    ("GET", "/api/events"),
    ("GET", "/api/suppliers/{id}"),
    ("GET", "/api/purchase-orders/{id}"),
    ("GET", "/api/admin/clock"),
    ("GET", "/api/admin/rules"),
    ("GET", "/api/admin/audit"),
    ("POST", "/api/admin/clock"),
    ("POST", "/api/actions/precheck"),
    ("POST", "/api/actions"),
    ("GET", "/api/actions/{of_action_id}"),
    ("POST", "/api/triage"),
}


def _mounted() -> set[tuple[str, str]]:
    """Every (method, path) under /api. FastAPI wraps included routers; their routes already carry
    the /api prefix, so the wrapped routers are read through `original_router`."""
    app = create_app(make_settings(), pool=FakePool(FakeConn({})))
    found: set[tuple[str, str]] = set()
    pending: list[Any] = list(app.routes)
    while pending:
        route = pending.pop()
        if hasattr(route, "original_router"):
            pending.extend(route.original_router.routes)
            continue
        path = getattr(route, "path", "")
        if not path.startswith("/api"):
            continue
        for method in getattr(route, "methods", set()) or set():
            if method not in ("HEAD", "OPTIONS"):
                found.add((method, path))
    return found


def test_every_route_of_the_contract_is_mounted_and_nothing_else_under_api() -> None:
    assert _mounted() == CONTRACT_ROUTES


def test_the_health_check_needs_no_session() -> None:
    client = TestClient(create_app(make_settings(), pool=FakePool(FakeConn({}))))
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_api_responses_are_not_cached_and_not_sniffed() -> None:
    client = TestClient(create_app(make_settings(), pool=FakePool(FakeConn({}))))
    response = client.get("/api/session")
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_the_health_check_is_not_marked_no_store() -> None:
    client = TestClient(create_app(make_settings(), pool=FakePool(FakeConn({}))))
    response = client.get("/health")
    assert "no-store" not in response.headers.get("Cache-Control", "")
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_the_docs_pages_are_not_served() -> None:
    client = TestClient(create_app(make_settings(), pool=FakePool(FakeConn({}))))
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_an_unknown_api_path_is_a_404() -> None:
    client = TestClient(create_app(make_settings(), pool=FakePool(FakeConn({}))))
    assert client.get("/api/nothing-here").status_code == 404


def test_the_entry_point_serves_on_loopback_with_the_configured_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    served: dict[str, Any] = {}

    def fake_run(app: Any, **kwargs: Any) -> None:
        served["app"] = app
        served.update(kwargs)

    monkeypatch.setattr(entry.uvicorn, "run", fake_run)
    monkeypatch.setenv("WEBAPI_AUTH", "dev")
    monkeypatch.setenv("PG_APP_PASSWORD", "pw-for-the-test-only")
    monkeypatch.setenv("ACTIONS_URL", "http://127.0.0.1:8099")
    monkeypatch.setenv("ACTIONS_TOKEN", "token-for-the-test-only")
    monkeypatch.setenv("WEBAPI_SESSION_SECRET", "s" * 40)
    monkeypatch.setenv("CT_ORG_ID", "org.ct.fixture")
    monkeypatch.setenv("WEBAPI_PORT", "8091")
    entry.main()
    assert served["host"] == "127.0.0.1"
    assert served["port"] == 8091
    assert served["app"] is not None


def test_the_entry_point_defaults_to_port_8090(monkeypatch: pytest.MonkeyPatch) -> None:
    served: dict[str, Any] = {}
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kw: served.update(kw))
    monkeypatch.setenv("WEBAPI_AUTH", "dev")
    monkeypatch.setenv("PG_APP_PASSWORD", "pw-for-the-test-only")
    monkeypatch.setenv("ACTIONS_URL", "http://127.0.0.1:8099")
    monkeypatch.setenv("ACTIONS_TOKEN", "token-for-the-test-only")
    monkeypatch.setenv("WEBAPI_SESSION_SECRET", "s" * 40)
    monkeypatch.setenv("CT_ORG_ID", "org.ct.fixture")
    monkeypatch.delenv("WEBAPI_PORT", raising=False)
    entry.main()
    assert served["port"] == 8090
