"""Stack smoke tests (Phase 0, task 0.9). They need the stack running: `make up`, then `make smoke`.

Each test is a Gate 0 check: Postgres schemas and extensions, ERPNext ping and login, open-foundry
GraphQL introspection with a Keycloak test-user token (production mode), and the ct-raw bucket.
They fail loudly when a service is down. They never skip.
"""

from __future__ import annotations

import http.client
import json
import re
import urllib.parse
from pathlib import Path

import boto3
import psycopg

REQUIRED_SCHEMAS = {"raw", "stg", "ont", "feat", "ops", "kl"}
REQUIRED_EXTENSIONS = {"vector", "pg_trgm"}
# Production mode disables introspection (Apollo), so the smoke query is __typename.
GRAPHQL_PING = "{ __typename }"
OIDC_CONNECT_PATH = "/auth/realms/openfoundry/protocol/openid-connect/token"
TEST_USER = "admin-test"


def _request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, bytes]:
    """Plain HTTP to a local service. http.client keeps urllib's file scheme out of reach."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        raise ValueError(f"smoke tests use local http URLs only: {url}")
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=30)
    try:
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _test_user_password(repo_root: Path, username: str) -> str:
    """Password from open-foundry's realm import: upstream test data, not one of our secrets."""
    realm_file = (
        repo_root / "platform" / "open-foundry" / "deploy" / "keycloak" / "openfoundry-realm.json"
    )
    realm = json.loads(realm_file.read_text(encoding="utf-8"))
    for user in realm.get("users", []):
        if user.get("username") == username:
            for credential in user.get("credentials", []):
                if credential.get("type") == "password":
                    return str(credential["value"])
    raise AssertionError(f"no password credential for {username} in {realm_file}")


def test_postgres_has_six_schemas_and_both_extensions(settings: dict[str, str]) -> None:
    with (
        psycopg.connect(
            host=settings.get("PG_HOST", "localhost"),
            port=int(settings.get("PG_PORT", "5432")),
            dbname=settings["PG_DB"],
            user=settings["PG_USER"],
            password=settings["PG_PASSWORD"],
            connect_timeout=10,
        ) as conn,
        conn.cursor() as cur,
    ):
        cur.execute("SELECT nspname FROM pg_namespace")
        schemas = {row[0] for row in cur.fetchall()}
        cur.execute("SELECT extname FROM pg_extension")
        extensions = {row[0] for row in cur.fetchall()}

    assert schemas >= REQUIRED_SCHEMAS, f"missing schemas: {REQUIRED_SCHEMAS - schemas}"
    assert extensions >= REQUIRED_EXTENSIONS, (
        f"missing extensions: {REQUIRED_EXTENSIONS - extensions}"
    )


def test_erpnext_ping_returns_pong(settings: dict[str, str]) -> None:
    base = settings.get("ERPNEXT_URL", "http://localhost:8080")
    status, body = _request("GET", f"{base}/api/method/ping")
    assert status == 200, body[:200]
    assert json.loads(body) == {"message": "pong"}


def test_erpnext_login_page_answers_200(settings: dict[str, str]) -> None:
    base = settings.get("ERPNEXT_URL", "http://localhost:8080")
    status, _ = _request("GET", f"{base}/login")
    assert status == 200


def test_openfoundry_graphql_answers_with_keycloak_token_and_refuses_without(
    settings: dict[str, str], repo_root: Path
) -> None:
    form = urllib.parse.urlencode(
        {
            "grant_type": "password",
            "client_id": "openfoundry",
            "username": TEST_USER,
            "password": _test_user_password(repo_root, TEST_USER),
        }
    ).encode("utf-8")
    keycloak = settings.get("OF_OIDC_ISSUER_BASE", "http://localhost:8180") + OIDC_CONNECT_PATH
    status, raw = _request(
        "POST",
        keycloak,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=form,
    )
    assert status == 200, raw[:300]
    token = str(json.loads(raw)["access_token"])

    api = settings.get("OF_API_URL", "http://localhost:4000")
    status, body = _request(
        "POST",
        f"{api}/graphql",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        body=json.dumps({"query": GRAPHQL_PING}).encode("utf-8"),
    )
    assert status == 200, body[:300]
    assert json.loads(body)["data"]["__typename"] == "Query"

    # Same query without a token must not be answered with data.
    status, body = _request(
        "POST",
        f"{api}/graphql",
        headers={"Content-Type": "application/json"},
        body=json.dumps({"query": GRAPHQL_PING}).encode("utf-8"),
    )
    assert status in (401, 403), body[:300]


def test_bucket_ct_raw_exists_on_local_s3(settings: dict[str, str]) -> None:
    client = boto3.client(
        "s3",
        endpoint_url=settings.get("S3_ENDPOINT", "http://localhost:8333"),
        aws_access_key_id=settings["S3_ACCESS_KEY"],
        aws_secret_access_key=settings["S3_SECRET_KEY"],
        region_name="us-east-1",
    )
    client.head_bucket(Bucket=settings.get("S3_BUCKET", "ct-raw"))


def test_compose_names_are_documented_in_env_example(repo_root: Path) -> None:
    """Every ${NAME} that compose reads must be listed in .env.example (no surprises on a clone)."""
    example = (repo_root / ".env.example").read_text(encoding="utf-8")
    compose = (repo_root / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    read_by_compose = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", compose))
    documented = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", example, flags=re.MULTILINE))
    missing = read_by_compose - documented
    assert not missing, f"compose reads names not in .env.example: {sorted(missing)}"
