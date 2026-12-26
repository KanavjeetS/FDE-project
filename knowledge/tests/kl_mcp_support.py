"""Offline fixtures for the task 8.8 tests: a local RSA key and JWKS, signed tokens, a fake backend
whose data is filtered by the caller's scope, a fake answer cache, and a live server on localhost.

Nothing here talks to Keycloak, Postgres or a model. The fake backend stands in for task 8.7.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from decimal import Decimal
from typing import Any

import httpx2
import jwt
import mcp
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp.client.streamable_http import streamable_http_client

from ct_knowledge.answer import Answer, GraphEvidence, MetricEvidence, ObjectEvidence, Passage
from ct_knowledge.auth import AUDIENCE, ONTOLOGY_ROLES, JwksCache, Scope

ISSUER = "http://localhost:8180/auth/realms/openfoundry"
KID = "kl-test-key"
HASH_FINANCE = "b" * 64
HASH_LEGAL = "c" * 64
HASH_PROCUREMENT = "d" * 64

_PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(key: rsa.RSAPrivateKey) -> dict[str, Any]:
    entry = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    entry.update({"kid": KID, "use": "sig", "alg": "RS256"})
    return entry


JWKS_DOCUMENT: dict[str, Any] = {"keys": [_jwk(_PRIVATE)]}


def jwks_cache() -> JwksCache:
    return JwksCache(lambda: JWKS_DOCUMENT)


def sign(
    *,
    username: str = "ct-buyer",
    roles: tuple[str, ...] = ("buyer",),
    aud: str | None = AUDIENCE,
    azp: str | None = AUDIENCE,
    iss: str = ISSUER,
    lifetime: int = 300,
    key: rsa.RSAPrivateKey | None = None,
    kid: str = KID,
    algorithm: str = "RS256",
) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": iss,
        "iat": now,
        "exp": now + lifetime,
        "preferred_username": username,
        "realm_access": {"roles": list(roles)},
    }
    if aud is not None:
        payload["aud"] = aud
    if azp is not None:
        payload["azp"] = azp
    if algorithm == "HS256":
        shared = "not-the-realm-key-but-long-enough-for-sha256"
        return jwt.encode(payload, shared, algorithm="HS256", headers={"kid": kid})
    signing_key = key or _PRIVATE
    return jwt.encode(payload, signing_key, algorithm="RS256", headers={"kid": kid})


def token_for(username: str, roles: tuple[str, ...] = ()) -> str:
    return sign(username=username, roles=roles)


def foreign_key_token() -> str:
    return sign(key=_OTHER, username="ct-buyer", roles=("buyer",))


# Fake data. Documents carry the group principals that may read them (the ACL union of D12).
DOCUMENTS: tuple[dict[str, Any], ...] = (
    {
        "text": "Holds on supplier invoices need a written comment.",
        "source_uri": "enterprise/s3/finance/hold-policy.md",
        "content_hash": HASH_FINANCE,
        "ordinal": 0,
        "principals": frozenset({"group:finance"}),
    },
    {
        "text": "Merger term sheet for legal review only.",
        "source_uri": "enterprise/sharepoint/legal/nda.md",
        "content_hash": HASH_LEGAL,
        "ordinal": 0,
        "principals": frozenset({"group:legal"}),
    },
    {
        "text": "Procurement playbook for purchase order approval.",
        "source_uri": "enterprise/s3/procurement/playbook.md",
        "content_hash": HASH_PROCUREMENT,
        "ordinal": 2,
        "principals": frozenset({"group:procurement"}),
    },
)
SUPPLIER_KEY = "sup.bpi.vendorID_0042"
ON_HOLD_ROWS = (
    {
        "supplier_id": SUPPLIER_KEY,
        "vendor_code": "vendorID_0042",
        "invoice_count": 2,
        "total_amount_eur": Decimal("1200.50"),
        "total_outstanding_eur": Decimal("1200.50"),
    },
)


def _ontology_visible(scope: Scope) -> bool:
    return any(f"role:{role}" in scope.principals for role in ONTOLOGY_ROLES)


def _doc_visible(scope: Scope, doc: Mapping[str, Any]) -> bool:
    return bool(doc["principals"] & scope.principals)


class FakeBackend:
    """A stand-in for task 8.7: scope filtering only, no database, no model. Records its calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def _log(self, method: str, scope: Scope) -> None:
        self.calls.append((method, scope.username))

    def search(self, scope: Scope, query: str, k: int) -> list[Passage]:
        self._log("search", scope)
        words = {word.lower().strip(".,?") for word in query.split()}
        hits: list[Passage] = []
        for doc in DOCUMENTS:
            if not _doc_visible(scope, doc):
                continue
            if words & {word.lower().strip(".,?") for word in str(doc["text"]).split()}:
                hits.append(
                    Passage(
                        text=str(doc["text"]),
                        source_uri=str(doc["source_uri"]),
                        content_hash=str(doc["content_hash"]),
                        ordinal=int(doc["ordinal"]),
                        score=1.0,
                    )
                )
        return hits[:k]

    def lookup(self, scope: Scope, kind: str, key: str) -> ObjectEvidence:
        self._log("lookup", scope)
        if kind == "supplier" and key == SUPPLIER_KEY and _ontology_visible(scope):
            return ObjectEvidence(
                kind=kind,
                key=key,
                found=True,
                fields={"name": "Acme Parts", "vendor_code": "vendorID_0042"},
            )
        return ObjectEvidence(kind=kind, key=key, found=False, fields={})

    def metric(self, scope: Scope, name: str, params: Mapping[str, Any]) -> MetricEvidence:
        self._log("metric", scope)
        rows = ON_HOLD_ROWS if name == "invoices_on_hold" and _ontology_visible(scope) else ()
        return MetricEvidence(
            name=name,
            view=f"kl.v_metric_{name}",
            rows=rows,
            value_column="total_amount_eur" if name == "invoices_on_hold" else None,
        )

    def neighbours(self, scope: Scope, kind: str, key: str, depth: int) -> GraphEvidence:
        self._log("neighbours", scope)
        nodes: tuple[Mapping[str, Any], ...] = ()
        if kind == "supplier" and key == SUPPLIER_KEY and _ontology_visible(scope):
            nodes = ({"type": "invoice", "key": "INV-1001"},)
        return GraphEvidence(kind=kind, key=key, neighbours=nodes)

    def sources(self, scope: Scope) -> list[dict[str, Any]]:
        self._log("sources", scope)
        counts: dict[str, int] = {}
        for doc in DOCUMENTS:
            if _doc_visible(scope, doc):
                system = str(doc["source_uri"]).split("/")[1]
                counts[system] = counts.get(system, 0) + 1
        return [{"source_system": name, "document_count": n} for name, n in sorted(counts.items())]


class FakeAnswerCache:
    """Keyed by scope hash and question, like kl.answer_cache: another scope never hits."""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], Answer] = {}

    def get(self, scope: Scope, question: str) -> tuple[int, Answer | None]:
        return 0, self.store.get((scope.hash(), question))

    def put(self, scope: Scope, question: str, generation: int, answer: Answer) -> None:
        self.store[(scope.hash(), question)] = answer


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@contextmanager
def live_server(app: Any) -> Iterator[str]:
    """Serve the ASGI app on 127.0.0.1 in a thread and yield its base URL."""
    port = free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("test server did not start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=15)


@asynccontextmanager
async def mcp_session(base_url: str, token: str | None) -> AsyncIterator[mcp.Client]:
    """An MCP client over streamable HTTP, sending the bearer token when one is given."""
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    async with httpx2.AsyncClient(headers=headers) as http:
        transport = streamable_http_client(f"{base_url}/mcp", http_client=http)
        async with mcp.Client(transport) as client:
            yield client


def result_text(result: Any) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)
