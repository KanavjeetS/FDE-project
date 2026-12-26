"""Run the knowledge MCP server: `python -m ct_knowledge` (PHASE_8_PLAN D6, task 8.8).

The server listens on 127.0.0.1 only, on KL_MCP_PORT (default 8765), over streamable HTTP at /mcp.
Settings come from .env and the process environment, as for the other data-plane commands:
  KL_MCP_PORT        port (default 8765)
  KL_OIDC_ISSUER     Keycloak realm issuer (default from KEYCLOAK_PORT and KEYCLOAK_REALM)
  KL_JWKS_URL        realm keys URL (default: the issuer's protocol/openid-connect/certs)
  KL_LLM             off (the only mode built here; answers are extractive)
  PG_APP_PASSWORD    the ct_app login that writes the audit log
No setting value and no token is printed.
"""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urlsplit

import uvicorn

from ct_dataplane.db import connect_app
from ct_dataplane.db import settings as dataplane_settings
from ct_knowledge.answer import ConfigError, llm_from_env
from ct_knowledge.audit import AuditSink, PgAuditSink
from ct_knowledge.auth import PRINCIPALS_PATH, JwksCache, load_users
from ct_knowledge.backend import DbAnswerCache, open_backend
from ct_knowledge.mcp_server import KnowledgeBackend, KnowledgeService, build_app
from ct_knowledge.read_pool import make_reader_pool

HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8765
DEFAULT_KEYCLOAK_PORT: Final = "8180"
DEFAULT_REALM: Final = "openfoundry"
JWKS_TIMEOUT_SECONDS: Final = 5.0


@dataclass(frozen=True)
class ServerConfig:
    host: str
    port: int
    issuer: str
    jwks_url: str


def server_config(env: Mapping[str, str]) -> ServerConfig:
    """The listening address and the token issuer. Refuses a port outside 1 to 65535."""
    raw_port = env.get("KL_MCP_PORT", "").strip() or str(DEFAULT_PORT)
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ConfigError("KL_MCP_PORT must be a port number") from exc
    if not 1 <= port <= 65535:
        raise ConfigError("KL_MCP_PORT must be a port number from 1 to 65535")
    keycloak_port = env.get("KEYCLOAK_PORT", "").strip() or DEFAULT_KEYCLOAK_PORT
    realm = env.get("KEYCLOAK_REALM", "").strip() or DEFAULT_REALM
    issuer = env.get("KL_OIDC_ISSUER", "").strip() or (
        f"http://localhost:{keycloak_port}/auth/realms/{realm}"
    )
    jwks_url = env.get("KL_JWKS_URL", "").strip() or f"{issuer}/protocol/openid-connect/certs"
    return ServerConfig(host=HOST, port=port, issuer=issuer, jwks_url=jwks_url)


def fetch_jwks(url: str) -> dict[str, Any]:
    """The realm's public keys as a JSON object. Only http and https URLs are opened."""
    if urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("the JWKS URL scheme must be http or https")
    with urllib.request.urlopen(url, timeout=JWKS_TIMEOUT_SECONDS) as reply:  # noqa: S310
        document = json.loads(reply.read().decode("utf-8"))
    if not isinstance(document, dict):
        raise ValueError("the JWKS document is not a JSON object")
    return document


def main(
    env: Mapping[str, str] | None = None,
    *,
    serve: Callable[..., Any] = uvicorn.run,
    backend_factory: Callable[[Mapping[str, str]], KnowledgeBackend] | None = None,
    sink: AuditSink | None = None,
) -> int:
    """Build the app and serve it on loopback. Runner, backend and sink can be injected for tests.

    The default backend is the kl.* database backend, with the answer cache on. An injected backend
    runs without a cache, so a test never reads or writes kl.answer_cache by accident."""
    values: dict[str, str] = dict(dataplane_settings() if env is None else env)
    config = server_config(values)
    llm = llm_from_env(values)
    default_wiring = backend_factory is None
    with ExitStack() as stack:
        pool = make_reader_pool(values) if default_wiring else None
        if pool is not None:
            stack.enter_context(pool)
            backend: KnowledgeBackend = open_backend(values, connect=pool.connection)
            cache: DbAnswerCache | None = DbAnswerCache(pool.connection)
        else:
            backend = (backend_factory or open_backend)(values)
            cache = DbAnswerCache(lambda: connect_app(values)) if default_wiring else None
        service = KnowledgeService(backend, llm=llm, cache=cache)
        # Audit uses distinct connections: a read pool must never acquire a writer's identity.
        audit: AuditSink = sink if sink is not None else PgAuditSink(lambda: connect_app(values))
        jwks = JwksCache(lambda: fetch_jwks(config.jwks_url))
        app = build_app(
            service,
            issuer=config.issuer,
            jwks=jwks,
            users=load_users(PRINCIPALS_PATH),
            sink=audit,
        )
        serve(app, host=config.host, port=config.port, log_level="info", access_log=False)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
