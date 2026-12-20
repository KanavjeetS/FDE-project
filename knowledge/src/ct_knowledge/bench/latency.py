"""End-to-end latency through the MCP HTTP endpoint (PHASE_8_PLAN G8.4 and D10).

The bench starts the knowledge server in this process (uvicorn in a thread, on KL_MCP_PORT, loopback
only), logs in each bench user with the Keycloak password grant, and calls the `ask` tool over
streamable HTTP. Each user's password is read from the env var named in ct-test-users.json; no value
is printed or stored. The server is stopped when the run ends.

Two passes run over the same (question, user) pairs: the first pass is cold (the answer cache for
the
data version is emptied first), the second repeats it and is served from the cache where it can be.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import uvicorn

from ct_dataplane.db import connect_app
from ct_knowledge import timing
from ct_knowledge.__main__ import fetch_jwks, server_config
from ct_knowledge.audit import PgAuditSink
from ct_knowledge.auth import JwksCache, load_users
from ct_knowledge.backend import DbAnswerCache, open_backend
from ct_knowledge.bench.common import BENCH_USERS, Question, password_envs, percentile
from ct_knowledge.ingest.embed import Embedder
from ct_knowledge.mcp_server import KnowledgeService, build_app

MCP_PATH: Final = "/mcp"
RPC_HEADERS: Final = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
BUDGET_MS: Final[dict[str, float]] = {"hybrid": 300.0, "sql": 100.0, "lookup": 100.0}
CACHE_HIT_BUDGET_MS: Final = 20.0
RERANK_BUDGET_MS: Final = 800.0
SERVER_TIMEOUT_S: Final = 20.0
TOKEN_TIMEOUT_S: Final = 15.0
# Top-level stages the server times inside one answer (ct_knowledge/timing.py). The client-side
# residual (serialise and transport) is the client total less the token check and these stages.
ANSWER_STAGES: Final = ("cache", "route", "retrieve", "answer")
RESIDUAL_STAGE: Final = "serialise_and_transport"


@dataclass(frozen=True)
class Served:
    """One MCP tools/call: the HTTP status, the answer it carried and the client-side time.

    stages are the server's own per-stage milliseconds for this answer; token_ms is its token check
    (from the Server-Timing header). Both are empty or None when the server did not send them."""

    username: str
    status: int
    ok: bool
    route: str
    cached: str
    ms: float
    route_ms: float | None
    retrieve_ms: float | None
    stages: dict[str, float] = field(default_factory=dict)
    token_ms: float | None = None


def fetch_token(issuer: str, username: str, password: str, *, client_id: str = "ct-kl") -> str:
    """An access token for the knowledge client by the password grant. Never logged."""
    body = urllib.parse.urlencode(
        {
            "grant_type": "password",
            "client_id": client_id,
            "username": username,
            "password": password,
            "scope": "openid",
        }
    ).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 - the realm token URL, http or https only
        f"{issuer}/protocol/openid-connect/token",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TOKEN_TIMEOUT_S) as reply:  # noqa: S310
        document = json.loads(reply.read().decode("utf-8"))
    token = document.get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError(f"no access token for {username}")
    return token


def tokens_for(values: Mapping[str, str], issuer: str, usernames: Sequence[str]) -> dict[str, str]:
    """Log in each bench user. Names the missing env var on failure, never its value."""
    envs = password_envs()
    found: dict[str, str] = {}
    for username in usernames:
        env_name = envs[username]
        password = values.get(env_name, "")
        if not password:
            raise RuntimeError(f"{env_name} is not set: source .env before the bench")
        found[username] = fetch_token(issuer, username, password)
    return found


def port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) == 0


class ServerThread:
    """The knowledge app served by uvicorn in a daemon thread. stop() ends only this server."""

    def __init__(self, app: Any, *, host: str, port: int) -> None:
        config = uvicorn.Config(
            app, host=host, port=port, log_level="warning", access_log=False, lifespan="on"
        )
        self.server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self.server.run, name="kl-mcp-bench", daemon=True)

    def start(self) -> None:
        self._thread.start()
        deadline = time.monotonic() + SERVER_TIMEOUT_S
        while not self.server.started:
            if not self._thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the knowledge MCP server did not start")
            time.sleep(0.05)

    def stop(self) -> None:
        self.server.should_exit = True
        self._thread.join(timeout=SERVER_TIMEOUT_S)


class McpClient:
    """Streamable-HTTP JSON-RPC over one persistent loopback connection."""

    def __init__(self, host: str, port: int) -> None:
        self._conn = http.client.HTTPConnection(host, port, timeout=30)

    def close(self) -> None:
        self._conn.close()

    def post_with_headers(
        self, token: str | None, payload: Mapping[str, Any], *, scheme: str = "Bearer"
    ) -> tuple[int, Any, Mapping[str, str]]:
        """POST one JSON-RPC message; also returns the reply headers (names lower-cased). token None
        sends no Authorization header (for the refusal tests)."""
        headers = dict(RPC_HEADERS)
        if token is not None:
            headers["Authorization"] = f"{scheme} {token}"
        self._conn.request(
            "POST", MCP_PATH, body=json.dumps(payload).encode("utf-8"), headers=headers
        )
        reply = self._conn.getresponse()
        raw = reply.read()
        try:
            body: Any = json.loads(raw) if raw else None
        except ValueError:
            body = None
        reply_headers = {name.lower(): value for name, value in reply.getheaders()}
        return reply.status, body, reply_headers

    def post(
        self, token: str | None, payload: Mapping[str, Any], *, scheme: str = "Bearer"
    ) -> tuple[int, Any]:
        """POST one JSON-RPC message. token None sends no Authorization header (for the refusal
        tests)."""
        status, body, _ = self.post_with_headers(token, payload, scheme=scheme)
        return status, body

    def call_tool(
        self, token: str, name: str, arguments: Mapping[str, Any], request_id: int = 1
    ) -> tuple[int, Any]:
        """One tools/call: the HTTP status and the decoded JSON-RPC reply (None when not JSON)."""
        return self.post(token, _rpc_call(name, arguments, request_id))

    def ask(self, token: str, username: str, question: str, request_id: int) -> Served:
        started = time.perf_counter()
        status, body, headers = self.post_with_headers(
            token, _rpc_call("ask", {"question": question}, request_id)
        )
        elapsed = (time.perf_counter() - started) * 1000
        token_stages = timing.parse_server_timing(headers.get(timing.SERVER_TIMING))
        return _served(username, status, body, elapsed, token_stages.get("token_check"))


def _rpc_call(name: str, arguments: Mapping[str, Any], request_id: int) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": dict(arguments)},
    }


def tool_payload(body: Any) -> dict[str, Any]:
    """The JSON object a tool returned in its text content, or {} for an error or an empty reply."""
    result = body.get("result") if isinstance(body, dict) else None
    if not isinstance(result, dict) or result.get("isError"):
        return {}
    content = result.get("content") or []
    if not content or not isinstance(content[0], dict):
        return {}
    try:
        parsed = json.loads(str(content[0].get("text", "")))
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _served(
    username: str, status: int, body: Any, elapsed: float, token_ms: float | None = None
) -> Served:
    answer: dict[str, Any] = {}
    result = body.get("result") if isinstance(body, dict) else None
    if isinstance(result, dict) and not result.get("isError"):
        content = result.get("content") or []
        if content and isinstance(content[0], dict):
            try:
                parsed = json.loads(str(content[0].get("text", "")))
                answer = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                answer = {}
    timings = answer.get("timings_ms") or {}
    ok = status == 200 and bool(answer)
    return Served(
        username=username,
        status=status,
        ok=ok,
        route=str(answer.get("route", "")),
        cached=str(answer.get("cached", "none")),
        ms=round(elapsed, 3),
        route_ms=timings.get("route"),
        retrieve_ms=timings.get("retrieve"),
        stages={str(name): float(ms) for name, ms in timings.items()},
        token_ms=token_ms,
    )


def _group(served: list[Served], route: str) -> list[Served]:
    return [s for s in served if s.ok and s.route == route and s.cached == "none"]


def _stage_figures(samples: list[Served]) -> dict[str, dict[str, Any]]:
    """p50 and p95 for every stage the server timed, the token check, and the client residual.

    The residual is the client total less the token check and the answer's own top stages. It is the
    serialisation and transport time, which is not timed separately on either side."""
    per_stage: dict[str, list[float]] = {}
    residuals: list[float] = []
    for sample in samples:
        if sample.token_ms is not None:
            per_stage.setdefault("token_check", []).append(sample.token_ms)
            server = sum(sample.stages.get(name, 0.0) for name in ANSWER_STAGES)
            residuals.append(max(0.0, sample.ms - sample.token_ms - server))
        for name, ms in sample.stages.items():
            per_stage.setdefault(name, []).append(ms)
    if residuals:
        per_stage[RESIDUAL_STAGE] = residuals
    return {
        name: {"n": len(values), "p50_ms": percentile(values, 50), "p95_ms": percentile(values, 95)}
        for name, values in per_stage.items()
    }


def _route_entry(route: str, samples: list[Served]) -> dict[str, Any]:
    latencies = [s.ms for s in samples]
    budget = BUDGET_MS.get(route)
    p95 = percentile(latencies, 95)
    if budget is None:
        verdict = "NO BUDGET (D10 sets none for this route)"
    elif not samples:
        verdict = "NO SAMPLES"
    else:
        verdict = "PASS" if p95 is not None and p95 <= budget else "FAIL"
    return {
        "route": route,
        "n": len(samples),
        "p50_ms": percentile(latencies, 50),
        "p95_ms": p95,
        "stages": _stage_figures(samples),
        "server_route_p50_ms": percentile(
            [s.route_ms for s in samples if s.route_ms is not None], 50
        ),
        "server_retrieve_p50_ms": percentile(
            [s.retrieve_ms for s in samples if s.retrieve_ms is not None], 50
        ),
        "server_retrieve_p95_ms": percentile(
            [s.retrieve_ms for s in samples if s.retrieve_ms is not None], 95
        ),
        "budget_ms": budget,
        "verdict": verdict,
    }


def evaluate(cold: list[Served], repeat: list[Served]) -> dict[str, Any]:
    """The D10 budget against the measured passes. A FAIL is a finding, never a reason to move a
    budget."""
    routes = [
        _route_entry(route, _group(cold, route)) for route in ("hybrid", "sql", "lookup", "graph")
    ]
    cache_hits = [s for s in repeat if s.ok and s.cached != "none"]
    cache_p95 = percentile([s.ms for s in cache_hits], 95)
    cache_entry = {
        "route": "cache hit",
        "n": len(cache_hits),
        "p50_ms": percentile([s.ms for s in cache_hits], 50),
        "p95_ms": cache_p95,
        "budget_ms": CACHE_HIT_BUDGET_MS,
        "verdict": "NO SAMPLES"
        if cache_p95 is None
        else ("PASS" if cache_p95 <= CACHE_HIT_BUDGET_MS else "FAIL"),
    }
    failures = sum(1 for s in cold + repeat if not s.ok)
    checked = [
        entry["verdict"] for entry in [*routes, cache_entry] if entry["verdict"] in ("PASS", "FAIL")
    ]
    verdict = "FAIL" if failures or "FAIL" in checked else ("PASS" if checked else "NO SAMPLES")
    return {
        "routes": routes,
        "cache_hit": cache_entry,
        "rerank": {
            "route": "hybrid + rerank",
            "budget_ms": RERANK_BUDGET_MS,
            "verdict": "NOT MEASURED (rerank is off: no reranker model)",
        },
        "failed_requests": failures,
        "verdict": verdict,
    }


def build_app_for(values: Mapping[str, str], *, embedder: Embedder | None = None) -> Any:
    """The knowledge app as `python -m ct_knowledge` builds it: the kl.* backend, the answer cache,
    the audit sink, the realm keys, the principals file. Used by the bench and by the gate tests."""
    config = server_config(values)
    service = KnowledgeService(
        open_backend(values, embedder=embedder),
        llm=None,
        cache=DbAnswerCache(lambda: connect_app(values)),
    )
    return build_app(
        service,
        issuer=config.issuer,
        jwks=JwksCache(lambda: fetch_jwks(config.jwks_url)),
        users=load_users(),
        sink=PgAuditSink(lambda: connect_app(values)),
    )


def run_http_latency(
    values: Mapping[str, str],
    questions: list[Question],
    *,
    purge_cache: Callable[[], None],
    embedder: Embedder | None = None,
    usernames: Sequence[str] = BENCH_USERS,
) -> dict[str, Any]:
    """Serve the knowledge app, run the cold and repeat passes over MCP HTTP, return the budget
    report."""
    config = server_config(values)
    if port_open(config.host, config.port):
        raise RuntimeError(f"port {config.port} is already in use: stop that process first")
    tokens = tokens_for(values, config.issuer, usernames)
    app = build_app_for(values, embedder=embedder)
    pairs = [(q.text, username) for q in questions for username in usernames]
    server = ServerThread(app, host=config.host, port=config.port)
    client = McpClient(config.host, config.port)
    server.start()
    try:
        client.post(tokens[usernames[0]], {"jsonrpc": "2.0", "id": 0, "method": "tools/list"})
        purge_cache()
        cold = _pass(client, tokens, pairs)
        repeat = _pass(client, tokens, pairs)
    finally:
        client.close()
        server.stop()
    report = evaluate(cold, repeat)
    report.update(
        {
            "transport": "streamable HTTP, stateless, JSON responses, 127.0.0.1",
            "pairs_per_pass": len(pairs),
            "cold_p50_ms": percentile([s.ms for s in cold], 50),
            "cold_p95_ms": percentile([s.ms for s in cold], 95),
            "repeat_p50_ms": percentile([s.ms for s in repeat], 50),
            "repeat_p95_ms": percentile([s.ms for s in repeat], 95),
            "repeat_cached": sum(1 for s in repeat if s.cached != "none"),
        }
    )
    return report


def _pass(
    client: McpClient, tokens: Mapping[str, str], pairs: list[tuple[str, str]]
) -> list[Served]:
    served: list[Served] = []
    for index, (question, username) in enumerate(pairs, start=1):
        served.append(client.ask(tokens[username], username, question, index))
    return served
