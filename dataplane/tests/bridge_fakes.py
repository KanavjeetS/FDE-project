"""In-memory fakes for the bridge tests (Phase 2, task 2.17; spec_2_16_2_17 section 4.1).

Not collected by pytest (no test_ prefix). The schema is read from packs/p2p/schema/*.odl and the
route allowlist from infra/docker-compose.yml, so the fake cannot drift from the pack silently.

- FakeBulkApi: the bulk route (POST /api/v1/bulk/upsert) in memory, to the depth the bridge needs.
- FakeKeycloak: the client-credentials token endpoint.
- FakeOpenFga: the Read and Write endpoints of one store, with OpenFGA 1.8.2 duplicate behaviour.
- Router: sends each request to the first fake whose URL fragment matches.
- FakeClock, FakeSleep: injected time.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from functools import cache
from pathlib import Path
from typing import Final
from urllib.parse import parse_qs, urlsplit

import psycopg
from psycopg import sql

from ct_dataplane.bridge.client import Response, Transport
from ct_dataplane.bridge.fixture import COLUMNS, Fixture, generate
from ct_dataplane.bridge.mapping import BRIDGED_OBJECT_TABLES

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
SCHEMA_DIR: Final[Path] = REPO_ROOT / "packs" / "p2p" / "schema"
COMPOSE: Final[Path] = REPO_ROOT / "infra" / "docker-compose.yml"
ROUTE_PATH: Final[str] = "/api/v1/bulk/upsert"
MAX_OPS: Final[int] = 1000
ID_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,199}")
DATETIME_RE: Final[re.Pattern[str]] = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})"
)
DATE_RE: Final[re.Pattern[str]] = re.compile(r"\d{4}-\d{2}-\d{2}")

_OBJECT_HEAD: Final[re.Pattern[str]] = re.compile(r"^type (\w+) @objectType \{$")
_LINK_HEAD: Final[re.Pattern[str]] = re.compile(
    r'^type (\w+) @linkType\(from: "(\w+)", to: "(\w+)", cardinality: (\w+)\) \{$'
)
_ENUM_HEAD: Final[re.Pattern[str]] = re.compile(r"^enum (\w+) \{$")
_FIELD: Final[re.Pattern[str]] = re.compile(r"^\s+(\w+): (\w+)(!?)(.*)$")
_ENUM_VALUE: Final[re.Pattern[str]] = re.compile(r"^\s+(\w+)$")


@dataclass(frozen=True)
class ObjectSchema:
    name: str
    props: Mapping[str, str]  # stored property -> datatype (id excluded: it is @primary)
    required: frozenset[str]  # stored properties declared with "!"


@dataclass(frozen=True)
class LinkSchema:
    name: str
    source: str
    target: str
    cardinality: str


@dataclass(frozen=True)
class Schema:
    objects: Mapping[str, ObjectSchema]
    links: Mapping[str, LinkSchema]
    enums: Mapping[str, frozenset[str]]


@cache
def load_schema() -> Schema:
    """Parse the p2p pack: object types, link types and enums, from the .odl files."""
    objects: dict[str, ObjectSchema] = {}
    links: dict[str, LinkSchema] = {}
    enums: dict[str, frozenset[str]] = {}
    for path in sorted(SCHEMA_DIR.glob("*.odl")):
        current: str | None = None
        kind = ""
        props: dict[str, str] = {}
        required: set[str] = set()
        values: set[str] = set()
        for line in path.read_text(encoding="utf-8").splitlines():
            if current is None:
                if (head := _OBJECT_HEAD.match(line)) is not None:
                    current, kind = head.group(1), "object"
                elif (link := _LINK_HEAD.match(line)) is not None:
                    current, kind = link.group(1), "link"
                    links[current] = LinkSchema(
                        current, link.group(2), link.group(3), link.group(4)
                    )
                    current = None
                elif (enum := _ENUM_HEAD.match(line)) is not None:
                    current, kind = enum.group(1), "enum"
                    values = set()
                continue
            if line == "}":
                if kind == "object":
                    objects[current] = ObjectSchema(current, dict(props), frozenset(required))
                else:
                    enums[current] = frozenset(values)
                current, props, required = None, {}, set()
                continue
            if kind == "enum":
                if (value := _ENUM_VALUE.match(line)) is not None:
                    values.add(value.group(1))
                continue
            field_match = _FIELD.match(line)
            if field_match is None or "@primary" in line:
                continue
            name, datatype, bang, rest = field_match.groups()
            if "@link" in rest or "@computed" in rest:
                continue
            props[name] = datatype
            if bang:
                required.add(name)
    return Schema(objects=objects, links=links, enums=enums)


def bulk_allowlist() -> frozenset[str]:
    """The BULK_UPSERT_TYPES string of the compose file (object and link type names)."""
    match = re.search(r'BULK_UPSERT_TYPES: "([^"]+)"', COMPOSE.read_text(encoding="utf-8"))
    if match is None:
        raise AssertionError("BULK_UPSERT_TYPES not found in infra/docker-compose.yml")
    return frozenset(part.strip() for part in match.group(1).split(",") if part.strip())


@dataclass(frozen=True)
class Recorded:
    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None
    timeout: float


def json_response(
    status: int, payload: object, headers: Mapping[str, str] | None = None
) -> Response:
    """A JSON answer. Header names are lower-cased, as urllib_transport returns them."""
    raw = json.dumps(payload).encode("utf-8")
    merged = {"content-type": "application/json", **(headers or {})}
    return Response(status, {name.lower(): value for name, value in merged.items()}, raw)


def error_response(
    status: int,
    code: str,
    *,
    errors: Sequence[tuple[int, str, str | None]] = (),
    retryable: bool = False,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """The route's error envelope (api-spec.md, Bulk upsert): {"error": {code, details, ...}}."""
    details: dict[str, object] = {"errorCount": len(errors), "errors": []}
    listed: list[dict[str, object]] = []
    for index, error_code, field_name in errors[:20]:
        entry: dict[str, object] = {"index": index, "code": error_code}
        if field_name is not None:
            entry["field"] = field_name
        listed.append(entry)
    details["errors"] = listed
    payload = {
        "error": {
            "code": code,
            "category": "validation",
            "message": "fake",
            "retryable": retryable,
            "details": details,
        }
    }
    return json_response(status, payload, headers)


@dataclass
class FakeClock:
    now: float = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class FakeSleep:
    delays: list[float] = field(default_factory=list)

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


class Router:
    """Sends a request to the first fake whose URL fragment appears in the URL."""

    def __init__(self, routes: Mapping[str, Transport]) -> None:
        self._routes = dict(routes)
        self.urls: list[str] = []

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Response:
        self.urls.append(url)
        for fragment, fake in self._routes.items():
            if fragment in url:
                return fake.request(method, url, headers, body, timeout)
        return Response(404, {}, b"")


class FakeKeycloak:
    """The token endpoint of one confidential client (client credentials)."""

    def __init__(self, client_id: str, client_secret: str, expires_in: int = 300) -> None:
        self._client_id = client_id
        self._secret = client_secret
        self._expires_in = expires_in
        self.issued = 0
        self.calls: list[Recorded] = []

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Response:
        self.calls.append(Recorded(method, url, dict(headers), body, timeout))
        form = parse_qs((body or b"").decode("utf-8"))
        if method != "POST" or form.get("grant_type") != ["client_credentials"]:
            return Response(400, {}, b"")
        if form.get("client_id") != [self._client_id] or form.get("client_secret") != [
            self._secret
        ]:
            return Response(401, {}, b"")
        self.issued += 1
        return json_response(
            200,
            {
                "access_token": f"TOKEN-{self.issued}",
                "expires_in": self._expires_in,
                "token_type": "Bearer",
            },
        )


class FakeOpenFga:
    """One OpenFGA store: Read pages of 100 and Write with the 1.8.2 duplicate behaviour."""

    def __init__(self, store_id: str = "store-fixture") -> None:
        self._store = store_id
        self.tuples: set[tuple[str, str, str]] = set()
        self.calls: list[Recorded] = []
        self.script: list[Response] = []

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Response:
        self.calls.append(Recorded(method, url, dict(headers), body, timeout))
        if self.script:
            return self.script.pop(0)
        path = urlsplit(url).path
        if path != f"/stores/{self._store}/read" and path != f"/stores/{self._store}/write":
            return Response(404, {}, b"")
        payload = json.loads(body or b"{}")
        if path.endswith("/read"):
            return self._read(payload)
        return self._write(payload)

    def _read(self, payload: Mapping[str, object]) -> Response:
        wanted = payload["tuple_key"]
        if not isinstance(wanted, dict):
            return error_response(400, "validation_error")
        page_size = int(payload.get("page_size", 100))  # type: ignore[call-overload]
        offset = int(str(payload.get("continuation_token") or "0"))
        matches = sorted(
            t
            for t in self.tuples
            if t[0] == wanted["user"]
            and t[1] == wanted["relation"]
            and t[2].startswith(wanted["object"])
        )
        page = matches[offset : offset + min(page_size, 100)]
        following = offset + min(page_size, 100)
        token = str(following) if following < len(matches) else ""
        tuples = [{"key": {"user": u, "relation": r, "object": o}} for u, r, o in page]
        return json_response(200, {"tuples": tuples, "continuation_token": token})

    def _write(self, payload: Mapping[str, object]) -> Response:
        writes = _keys(payload.get("writes"))
        deletes = _keys(payload.get("deletes"))
        if len(writes) + len(deletes) > 100:
            return json_response(400, {"code": "validation_error", "message": "too many tuples"})
        for key in writes:
            if key in self.tuples:
                return json_response(
                    400,
                    {
                        "code": "write_failed_due_to_invalid_input",
                        "message": "cannot write a tuple which already exists",
                    },
                )
        for key in deletes:
            if key not in self.tuples:
                return json_response(
                    400,
                    {
                        "code": "write_failed_due_to_invalid_input",
                        "message": "cannot delete a tuple which does not exist",
                    },
                )
        self.tuples.update(writes)
        self.tuples.difference_update(deletes)
        return json_response(200, {})


def _keys(section: object) -> list[tuple[str, str, str]]:
    if not isinstance(section, dict):
        return []
    return [
        (str(k["user"]), str(k["relation"]), str(k["object"]))
        for k in section.get("tuple_keys", [])
    ]


def _value_issue(datatype: str, value: object, enums: Mapping[str, frozenset[str]]) -> str | None:
    """None when the value is valid for the datatype, else the route's issue code (B5, B6)."""
    if value is None:
        return None
    if datatype in ("String", "ID"):
        if not isinstance(value, str):
            return "INVALID_VALUE"
        try:
            raw = value.encode("utf-8")
        except UnicodeEncodeError:
            return "INVALID_VALUE"
        if "\x00" in value or len(raw) > 65536:
            return "INVALID_VALUE"
        return None
    if datatype == "Boolean":
        return None if isinstance(value, bool) else "INVALID_VALUE"
    if datatype == "Int":
        ok = isinstance(value, int) and not isinstance(value, bool) and -(2**31) <= value < 2**31
        return None if ok else "INVALID_VALUE"
    if datatype == "Float":
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        return None if ok and math.isfinite(float(value)) else "INVALID_VALUE"  # type: ignore[arg-type]
    if datatype == "DateTime":
        return None if isinstance(value, str) and DATETIME_RE.fullmatch(value) else "INVALID_VALUE"
    if datatype == "Date":
        if not isinstance(value, str) or not DATE_RE.fullmatch(value):
            return "INVALID_VALUE"
        try:
            date.fromisoformat(value)
        except ValueError:
            return "INVALID_VALUE"
        return None
    if datatype in enums:
        return None if isinstance(value, str) and value in enums[datatype] else "INVALID_VALUE"
    return "UNSUPPORTED_TYPE"


def _link_key(link_type: str, source: str, target: str) -> str:
    digest = hashlib.sha256(f"{link_type}\x00{source}\x00{target}".encode()).hexdigest()
    return "lk:" + digest[:32]


class FakeBulkApi:
    """POST /api/v1/bulk/upsert in memory: validation, atomic apply, counts (api-spec.md)."""

    def __init__(self) -> None:
        self._schema = load_schema()
        self._allowed = bulk_allowlist()
        self.objects: dict[tuple[str, str], dict[str, object]] = {}
        self.links: dict[tuple[str, str], tuple[str, str]] = {}
        self.requests: list[Recorded] = []
        self.script: list[Response] = []

    def seed_object(self, type_name: str, object_id: str, props: Mapping[str, object]) -> None:
        self.objects[(type_name, object_id)] = dict(props)

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Response:
        self.requests.append(Recorded(method, url, dict(headers), body, timeout))
        if self.script:
            return self.script.pop(0)
        if urlsplit(url).path != ROUTE_PATH or method != "POST":
            return Response(404, {}, b"")
        auth = headers.get("Authorization", "")
        if not auth.startswith("Bearer TOKEN-"):  # the fake token endpoint issues TOKEN-<n>
            return error_response(401, "UNAUTHENTICATED")
        try:
            payload = json.loads(body or b"")
        except ValueError:
            return error_response(400, "VALIDATION_ERROR", errors=[(-1, "INVALID_JSON", None)])
        return self._batch(payload)

    def _batch(self, payload: object) -> Response:
        if not isinstance(payload, dict):
            return error_response(400, "VALIDATION_ERROR", errors=[(-1, "INVALID_BODY", None)])
        if "tenantId" in payload:
            return error_response(400, "TENANT_IN_BODY")
        batch_id = payload.get("batchId")
        ops = payload.get("operations")
        if not isinstance(batch_id, str) or not ID_RE.fullmatch(batch_id):
            return error_response(400, "VALIDATION_ERROR", errors=[(-1, "INVALID_ID", "batchId")])
        if not isinstance(ops, list) or not ops:
            return error_response(400, "VALIDATION_ERROR", errors=[(-1, "EMPTY_BATCH", None)])
        if len(ops) > MAX_OPS:
            return error_response(413, "BATCH_TOO_LARGE")
        compare = payload.get("compareProperty")
        has_object = any(isinstance(op, dict) and op.get("op") == "upsertObject" for op in ops)
        if has_object and not isinstance(compare, str):
            return error_response(400, "VALIDATION_ERROR", errors=[(-1, "COMPARE_PROPERTY", None)])
        for op in ops:
            if not isinstance(op, dict):
                return error_response(400, "VALIDATION_ERROR", errors=[(-1, "INVALID_OP", None)])
            is_object = op.get("op") in ("upsertObject", "deleteObject")
            type_name = op.get("type") if is_object else op.get("linkType")
            if type_name not in self._allowed:
                return error_response(400, "TYPE_NOT_ALLOWED")
        issues = self._validate(ops, compare if isinstance(compare, str) else None)
        if issues:
            return error_response(400, "VALIDATION_ERROR", errors=issues)
        return self._apply(batch_id, ops, compare if isinstance(compare, str) else None)

    def _validate(
        self, ops: Sequence[object], compare: str | None
    ) -> list[tuple[int, str, str | None]]:
        issues: list[tuple[int, str, str | None]] = []
        seen: set[tuple[object, ...]] = set()
        for index, raw in enumerate(ops):
            op = raw if isinstance(raw, dict) else {}
            if op.get("op") == "upsertObject":
                issues += self._validate_object(index, op, compare)
                marker: tuple[object, ...] = ("object", op.get("type"), op.get("id"))
            elif op.get("op") == "upsertLink":
                issues += self._validate_link(index, op)
                marker = ("link", op.get("linkType"), op.get("from"), op.get("to"))
            elif op.get("op") == "deleteObject":
                if set(op) != {"op", "type", "id"} or not isinstance(op.get("id"), str):
                    issues.append((index, "INVALID_OP", None))
                    continue
                marker = ("object", op.get("type"), op.get("id"))
            elif op.get("op") == "deleteLink":
                if set(op) != {"op", "linkType", "from", "to"}:
                    issues.append((index, "INVALID_OP", None))
                    continue
                marker = ("link", op.get("linkType"), op.get("from"), op.get("to"))
            else:
                issues.append((index, "INVALID_OP", None))
                continue
            if marker in seen:
                issues.append((index, "DUPLICATE_KEY", None))
            seen.add(marker)
        return issues

    def _validate_object(
        self, index: int, op: Mapping[str, object], compare: str | None
    ) -> list[tuple[int, str, str | None]]:
        issues: list[tuple[int, str, str | None]] = []
        if set(op) != {"op", "type", "id", "properties"}:
            issues.append((index, "INVALID_OP", None))
            return issues
        type_name = str(op["type"])
        schema = self._schema.objects[type_name]
        if not isinstance(op["id"], str) or not ID_RE.fullmatch(op["id"]):
            issues.append((index, "INVALID_ID", "id"))
        properties = op["properties"]
        if not isinstance(properties, dict):
            return [*issues, (index, "INVALID_OP", None)]
        for name, value in properties.items():
            if name.startswith("_") or name == "id":
                issues.append((index, "PROTECTED_FIELD", name))
            elif name not in schema.props:
                issues.append((index, "UNKNOWN_PROPERTY", name))
            else:
                code = _value_issue(schema.props[name], value, self._schema.enums)
                if code is not None:
                    issues.append((index, code, name))
        for name in sorted(schema.required):
            if properties.get(name) is None:
                issues.append((index, "REQUIRED", name))
        if compare is not None and compare not in schema.props:
            issues.append((index, "COMPARE_PROPERTY", compare))
        elif compare is not None and properties.get(compare) is None:
            issues.append((index, "REQUIRED", compare))
        return issues

    def _validate_link(
        self, index: int, op: Mapping[str, object]
    ) -> list[tuple[int, str, str | None]]:
        allowed = {"op", "linkType", "from", "to", "id", "properties", "replaceExisting"}
        if set(op) - allowed or not {
            "op",
            "linkType",
            "from",
            "to",
        } <= set(op):
            return [(index, "INVALID_OP", None)]
        issues: list[tuple[int, str, str | None]] = []
        for name in ("from", "to", "id"):
            value = op.get(name)
            if value is not None and not (isinstance(value, str) and ID_RE.fullmatch(value)):
                issues.append((index, "INVALID_ID", name))
        properties = op.get("properties")
        if properties not in (None, {}):
            issues.append((index, "UNKNOWN_PROPERTY", None))
        return issues

    def _apply(self, batch_id: str, ops: Sequence[object], compare: str | None) -> Response:
        # Values are replaced, never mutated, so a shallow copy restores the state exactly.
        objects_before = dict(self.objects)
        links_before = dict(self.links)
        link_index = _LinkIndex(self.links)
        stale_index = False
        counts: dict[str, dict[str, int]] = {
            "objects": {"created": 0, "updated": 0, "unchanged": 0, "deleted": 0},
            "links": {
                "created": 0,
                "updated": 0,
                "unchanged": 0,
                "deleted": 0,
                "replaced": 0,
                "cascaded": 0,
            },
        }
        issues: list[tuple[int, str, str | None]] = []
        conflict = False
        for index, raw in enumerate(ops):
            op = dict(raw) if isinstance(raw, dict) else {}
            if op["op"] == "upsertObject":
                self._apply_object(op, compare, counts["objects"])
                continue
            if op["op"] == "deleteObject":
                self._delete_object(op, counts["objects"], counts["links"])
                stale_index = True
                continue
            if op["op"] == "deleteLink":
                self._delete_link(op, counts["links"])
                stale_index = True
                continue
            if stale_index:  # rebuilt once before the next link, not after every delete
                link_index, stale_index = _LinkIndex(self.links), False
            endpoint_ok, cardinality_ok = self._apply_link(op, counts["links"], link_index)
            if not endpoint_ok:
                issues.append((index, "LINK_ENDPOINT_NOT_FOUND", None))
            if not cardinality_ok:
                conflict = True
        if issues or conflict:
            self.objects, self.links = objects_before, links_before
            if conflict and not issues:
                return error_response(409, "CARDINALITY_VIOLATION")
            return error_response(400, "LINK_ENDPOINT_NOT_FOUND", errors=issues)
        body = {
            "data": {
                "batchId": batch_id,
                "objects": counts["objects"],
                "links": counts["links"],
                "tuples": {"minted": 0, "failed": 0},
            }
        }
        return json_response(200, body)

    def _apply_object(
        self, op: Mapping[str, object], compare: str | None, counts: dict[str, int]
    ) -> None:
        type_name = str(op["type"])
        key = (type_name, str(op["id"]))
        schema = self._schema.objects[type_name]
        props = dict(op["properties"])  # type: ignore[call-overload]
        new = {name: props.get(name) for name in schema.props}
        existing = self.objects.get(key)
        if existing is None:
            counts["created"] += 1
            self.objects[key] = new
            return
        revived = existing.get("__deleted") is True
        if compare is not None:
            same = existing.get(compare) == new.get(compare)
        else:
            same = {k: v for k, v in existing.items() if not k.startswith("__")} == new
        if same and not revived:
            counts["unchanged"] += 1
            return
        counts["updated"] += 1
        self.objects[key] = new

    def _delete_object(
        self, op: Mapping[str, object], counts: dict[str, int], link_counts: dict[str, int]
    ) -> None:
        """Soft delete (fork patch 4b): a live row gets the __deleted mark; its live links go."""
        type_name, object_id = str(op["type"]), str(op["id"])
        existing = self.objects.get((type_name, object_id))
        if existing is None or existing.get("__deleted") is True:
            counts["unchanged"] += 1
            return
        self.objects[(type_name, object_id)] = {**existing, "__deleted": True}
        counts["deleted"] += 1
        for (link_type, key), (source, target) in list(self.links.items()):
            schema = self._schema.links[link_type]
            if (schema.source == type_name and source == object_id) or (
                schema.target == type_name and target == object_id
            ):
                del self.links[(link_type, key)]
                link_counts["cascaded"] += 1

    def _delete_link(self, op: Mapping[str, object], counts: dict[str, int]) -> None:
        link_type = str(op["linkType"])
        source, target = str(op["from"]), str(op["to"])
        key = _link_key(link_type, source, target)
        if self.links.get((link_type, key)) == (source, target):
            del self.links[(link_type, key)]
            counts["deleted"] += 1
        else:
            counts["unchanged"] += 1

    def _apply_link(
        self, op: Mapping[str, object], counts: dict[str, int], index: _LinkIndex
    ) -> tuple[bool, bool]:
        link_type = str(op["linkType"])
        schema = self._schema.links[link_type]
        source, target = str(op["from"]), str(op["to"])
        if (schema.source, source) not in self.objects or (
            schema.target,
            target,
        ) not in self.objects:
            return False, True
        key = str(op["id"]) if op.get("id") is not None else _link_key(link_type, source, target)
        clashing = index.clashing(link_type, key, source, target, schema.cardinality)
        if clashing and op.get("replaceExisting") is True:
            for other in sorted(clashing):
                old = self.links.pop((link_type, other))
                index.remove(link_type, other, old)
                counts["replaced"] += 1
            clashing = set()
        if clashing:
            return True, False
        current = self.links.get((link_type, key))
        if current == (source, target):
            counts["unchanged"] += 1
        else:
            counts["updated" if current is not None else "created"] += 1
            self.links[(link_type, key)] = (source, target)
            index.move(link_type, key, current, (source, target))
        return True, True


class _LinkIndex:
    """The links of one batch by (type, endpoint): the M:1 and 1:1 clash check (B18), no scan."""

    def __init__(self, links: Mapping[tuple[str, str], tuple[str, str]]) -> None:
        self._from: dict[tuple[str, str], set[str]] = {}
        self._to: dict[tuple[str, str], set[str]] = {}
        for (link_type, key), (source, target) in links.items():
            self._add(link_type, key, source, target)

    def _add(self, link_type: str, key: str, source: str, target: str) -> None:
        self._from.setdefault((link_type, source), set()).add(key)
        self._to.setdefault((link_type, target), set()).add(key)

    def clashing(
        self, link_type: str, key: str, source: str, target: str, cardinality: str
    ) -> set[str]:
        found: set[str] = set()
        if cardinality in ("MANY_TO_ONE", "ONE_TO_ONE"):
            found |= self._from.get((link_type, source), set())
        if cardinality == "ONE_TO_ONE":
            found |= self._to.get((link_type, target), set())
        found.discard(key)
        return found

    def remove(self, link_type: str, key: str, old: tuple[str, str]) -> None:
        self._from[(link_type, old[0])].discard(key)
        self._to[(link_type, old[1])].discard(key)

    def move(
        self,
        link_type: str,
        key: str,
        old: tuple[str, str] | None,
        new: tuple[str, str],
    ) -> None:
        if old is not None:
            self._from[(link_type, old[0])].discard(key)
            self._to[(link_type, old[1])].discard(key)
        self._add(link_type, key, new[0], new[1])


class FakeOntReader:
    """ont served from memory with the OntReader interface (spec 4.1). Tests may edit the rows."""

    def __init__(self, tables: Mapping[str, list[dict[str, object]]]) -> None:
        self.tables: dict[str, list[dict[str, object]]] = {
            table: [dict(row) for row in rows] for table, rows in tables.items()
        }

    @classmethod
    def from_fixture(cls) -> FakeOntReader:
        """The 14 bridged tables of the seeded fixture, one dict per row (column -> value)."""
        fixture = _fixture()
        return cls(
            {
                table: [dict(zip(COLUMNS[table], row, strict=True)) for row in fixture.rows[table]]
                for table in BRIDGED_OBJECT_TABLES
            }
        )

    def __enter__(self) -> FakeOntReader:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def row(self, table: str, row_id: str) -> dict[str, object]:
        """The live row object itself (not a copy), so a test can change it."""
        for row in self.tables[table]:
            if str(row["id"]) == row_id:
                return row
        raise KeyError(row_id)

    def delete(self, table: str, row_id: str) -> None:
        """A hard delete in ont (B26: ont has no soft delete)."""
        self.tables[table] = [row for row in self.tables[table] if str(row["id"]) != row_id]

    def objects(self, table: str) -> Iterator[dict[str, object]]:
        for row in sorted(self.tables.get(table, []), key=lambda r: str(r["id"])):
            yield dict(row)

    def links(self, table: str, fk_column: str) -> Iterator[tuple[str, str]]:
        for row in sorted(self.tables.get(table, []), key=lambda r: str(r["id"])):
            if row.get(fk_column) is not None:
                yield str(row["id"]), str(row[fk_column])

    def organizations(self) -> tuple[str, ...]:
        return tuple(sorted(str(row["id"]) for row in self.tables.get("organization", [])))


@cache
def _fixture() -> Fixture:
    return generate()


class FakeOfDb:
    """The open-foundry read side (spec 2.9, the OfRows protocol) over the FakeBulkApi state."""

    def __init__(self, api: FakeBulkApi) -> None:
        self._api = api

    def objects(self, type_name: str, props: Sequence[str]) -> dict[str, dict[str, object]]:
        rows: dict[str, dict[str, object]] = {}
        for (stored_type, row_id), stored in self._api.objects.items():
            if stored_type != type_name:
                continue
            row: dict[str, object] = {
                "deleted": stored.get("__deleted") is True,
                "ontHash": stored.get("ontHash"),
            }
            for name in props:
                row[name] = stored.get(name)
            rows[row_id] = row
        return rows

    def pairs(self, link_name: str) -> set[tuple[str, str]]:
        return {pair for (link_type, _), pair in self._api.links.items() if link_type == link_name}


class FakeOfCursor:
    def __init__(self, conn: FakeOfConnection) -> None:
        self._conn = conn
        self._rows: list[tuple[object, ...]] = []

    def __enter__(self) -> FakeOfCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, query: sql.Composable | str, params: Sequence[object] | None = None) -> None:
        text = query.as_string(None) if isinstance(query, sql.Composable) else str(query)
        self._conn.statements.append((text, tuple(params or ())))
        match = re.search(r'public\."?(\w+)', text)
        table = match.group(1) if match else ""
        if table in self._conn.fail_tables:
            raise psycopg.Error("refused")
        self._rows = list(self._conn.rows_by_table.get(table, []))

    def fetchall(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class FakeOfConnection:
    """A psycopg-like connection to the open-foundry database: records statements, canned rows."""

    def __init__(
        self,
        rows_by_table: Mapping[str, list[tuple[object, ...]]] | None = None,
        fail_tables: Sequence[str] = (),
    ) -> None:
        self.rows_by_table = dict(rows_by_table or {})
        self.fail_tables = frozenset(fail_tables)
        self.statements: list[tuple[str, tuple[object, ...]]] = []

    def cursor(self) -> FakeOfCursor:
        return FakeOfCursor(self)

    def close(self) -> None:
        return None
