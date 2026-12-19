"""Host tests for the learner-site secret rotation (task 3.20, spec section 9.3, rotate.py).

rotate runs against a gateway. The tests use an in-memory site that keeps the parts rotate touches
(site key, __Auth rows, users and their keys) and records the order of the calls. The frappe
adapter is tested against fake frappe modules. The live check is in
tests/smoke/test_reset_learner_live.py.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import secrets
import stat
import string
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

from ct_hooks.projection import rotate  # noqa: E402
from ct_hooks.projection.rotate import (  # noqa: E402
    FrappeGateway,
    RotateError,
    fingerprint,
    fingerprint_of,
    new_encryption_key,
    run,
)

BOOTSTRAP = CT_HOOKS_ROOT / "ct_hooks" / "projection" / "bootstrap.py"
SERVICE = "ct-service@ct.localhost"
ALICE = "alice@bpi.example"
BOB = "bob@bpi.example"
CAROL = "carol@bpi.example"
OLD_KEY = "golden-site-key-from-the-snapshot"
GOLDEN_ADMIN = "golden-admin-password"
POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")


class FakeSite:
    """The parts of a site that rotate touches. `log` keeps the order of the writes."""

    def __init__(self) -> None:
        self.key: str | None = OLD_KEY
        self.users: dict[str, str | None] = {
            "Administrator": None,
            SERVICE: "svc-golden-key",
            ALICE: "alice-golden-key",
            BOB: None,
            CAROL: "carol-golden-key",
        }
        self.passwords: dict[str, str] = {"Administrator": GOLDEN_ADMIN}
        # (doctype, name, fieldname) -> encrypted. Encrypted rows are unreadable under a new key.
        self.auth: dict[tuple[str, str, str], bool] = {
            ("User", "Administrator", "password"): False,
            ("User", BOB, "password"): False,
            ("User", ALICE, "api_secret"): True,
            ("User", SERVICE, "api_secret"): True,
            ("User", CAROL, "api_secret"): True,
            ("Email Account", "Support", "password"): True,
            ("Email Account", "Billing", "password"): True,
        }
        self.api_secrets: dict[str, str] = {}
        self.secret_key: dict[str, str | None] = {}  # the key each api_secret was encrypted with
        self.log: list[str] = []

    def current_key(self) -> str | None:
        return self.key

    def set_encryption_key(self, key: str) -> None:
        self.key = key
        self.log.append("set_key")

    def encrypted_fields(self) -> list[tuple[str, str]]:
        return [(doctype, field) for (doctype, _name, field), enc in self.auth.items() if enc]

    def delete_encrypted(self) -> None:
        self.auth = {row: enc for row, enc in self.auth.items() if not enc}
        self.log.append("delete_encrypted")

    def user_exists(self, name: str) -> bool:
        return name in self.users

    def users_with_api_key(self) -> list[str]:
        return [user for user, api_key in self.users.items() if api_key]

    def set_password(self, user: str, password: str) -> None:
        self.passwords[user] = password
        self.auth[("User", user, "password")] = False
        self.log.append("set_password")

    def set_api_key(self, user: str, api_key: str) -> None:
        self.users[user] = api_key
        self.log.append("set_api_key")

    def set_api_secret(self, user: str, api_secret: str) -> None:
        self.api_secrets[user] = api_secret
        self.secret_key[user] = self.key
        self.auth[("User", user, "api_secret")] = True
        self.log.append("set_api_secret")

    def new_hash(self, length: int) -> str:
        return secrets.token_hex(length)[:length]

    def commit(self) -> None:
        self.log.append("commit")

    def clear_cache(self) -> None:
        self.log.append("clear_cache")


@pytest.fixture
def site() -> FakeSite:
    return FakeSite()


@pytest.fixture
def out(tmp_path: Path) -> Path:
    return tmp_path / ".rotate-learner1.json"


def _secrets_of(path: Path) -> dict[str, str]:
    data: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"ADMIN_PASSWORD", "API_KEY", "API_SECRET"}
    return data


def _bootstrap_constant(name: str) -> object:
    tree = ast.parse(BOOTSTRAP.read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
            and isinstance(node.value, ast.Constant)
        ):
            return node.value.value
    raise AssertionError(f"{name} is not a constant in bootstrap.py")


# -- the return value, the out file, and the secrets it holds ----------------


def test_the_return_value_holds_no_secret_from_the_out_file(site: FakeSite, out: Path) -> None:
    result = run(str(out), gateway=site)
    dumped = json.dumps(result)
    for value in _secrets_of(out).values():
        assert value not in dumped


@POSIX_ONLY
def test_the_out_file_is_created_with_mode_0600(site: FakeSite, out: Path) -> None:
    run(str(out), gateway=site)
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


@POSIX_ONLY
def test_a_stale_out_file_is_rewritten_with_mode_0600(site: FakeSite, out: Path) -> None:
    out.write_text("stale", encoding="utf-8")
    out.chmod(0o644)
    run(str(out), gateway=site)
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert "stale" not in out.read_text(encoding="utf-8")


def test_the_out_file_holds_the_admin_password_and_the_service_key(
    site: FakeSite, out: Path
) -> None:
    run(str(out), gateway=site)
    data = _secrets_of(out)
    assert data["ADMIN_PASSWORD"] == site.passwords["Administrator"]
    assert data["API_KEY"] == site.users[SERVICE]
    assert data["API_SECRET"] == site.api_secrets[SERVICE]


# -- what is deleted and rotated ---------------------------------------------


def test_deleted_encrypted_rows_are_counted_per_doctype_and_field(
    site: FakeSite, out: Path
) -> None:
    result = run(str(out), gateway=site)
    assert result["deleted_encrypted"] == {"Email Account.password": 2, "User.api_secret": 3}
    assert ("Email Account", "Support", "password") not in site.auth
    assert site.auth[("User", BOB, "password")] is False


def test_every_user_with_an_api_key_and_the_service_user_get_new_keys(
    site: FakeSite, out: Path
) -> None:
    before = dict(site.users)
    result = run(str(out), gateway=site)
    for user in (ALICE, CAROL, SERVICE):
        assert site.users[user] is not None
        assert site.users[user] != before[user]
        assert len(site.users[user] or "") == 15
        assert len(site.api_secrets[user]) == 15
    assert site.users[BOB] is None
    assert site.users["Administrator"] is None
    assert result["rotated_users"] == 3


def test_the_service_user_gets_keys_even_without_an_api_key(site: FakeSite, out: Path) -> None:
    site.users[SERVICE] = None
    result = run(str(out), gateway=site)
    assert site.users[SERVICE] is not None
    assert _secrets_of(out)["API_KEY"] == site.users[SERVICE]
    assert result["rotated_users"] == 3


def test_the_administrator_password_is_replaced_and_written_to_the_file(
    site: FakeSite, out: Path
) -> None:
    run(str(out), gateway=site)
    new = site.passwords["Administrator"]
    assert new != GOLDEN_ADMIN
    assert len(new) == 32
    assert new.isalnum()
    assert _secrets_of(out)["ADMIN_PASSWORD"] == new


def test_api_secrets_are_encrypted_with_the_new_key(site: FakeSite, out: Path) -> None:
    run(str(out), gateway=site)
    assert site.key != OLD_KEY
    assert set(site.secret_key.values()) == {site.key}


def test_the_key_is_set_first_and_the_work_is_committed_before_the_cache_is_cleared(
    site: FakeSite, out: Path
) -> None:
    run(str(out), gateway=site)
    assert site.log[0] == "set_key"
    assert site.log[1] == "delete_encrypted"
    assert site.log[-2:] == ["commit", "clear_cache"]
    assert site.log.count("set_api_secret") == 3


# -- the key, the fingerprint, and refusals ----------------------------------


def test_the_new_encryption_key_has_the_fernet_format(site: FakeSite, out: Path) -> None:
    assert len(base64.urlsafe_b64decode(new_encryption_key())) == 32
    run(str(out), gateway=site)
    assert len(base64.urlsafe_b64decode(site.key or "")) == 32


def test_the_fingerprint_changes_when_the_key_is_rotated(site: FakeSite, out: Path) -> None:
    before = fingerprint(gateway=site)
    result = run(str(out), gateway=site)
    after = fingerprint(gateway=site)
    assert before == hashlib.sha256(OLD_KEY.encode("utf-8")).hexdigest()[:12]
    assert after != before
    assert after == result["key_fingerprint"]
    assert len(after) == 12
    assert all(char in string.hexdigits for char in after)


def test_fingerprint_of_a_site_without_an_encryption_key_is_none(site: FakeSite) -> None:
    site.key = None
    assert fingerprint(gateway=site) == "none"


def test_none_can_never_be_a_real_fingerprint() -> None:
    real = fingerprint_of(new_encryption_key())
    assert len(real) == 12
    assert all(char in string.hexdigits for char in real)
    assert real != "none"


def test_a_site_without_an_encryption_key_rotates_to_a_real_fingerprint(
    site: FakeSite, out: Path
) -> None:
    # The golden site has no key until ERPNext first stores an encrypted value (G3.14).
    site.key = None
    assert fingerprint(gateway=site) == "none"
    result = run(str(out), gateway=site)
    after = fingerprint(gateway=site)
    assert after != "none"
    assert len(after) == 12
    assert after == result["key_fingerprint"]


def test_a_site_without_the_service_user_is_refused_before_anything_changes(
    site: FakeSite, out: Path
) -> None:
    del site.users[SERVICE]
    with pytest.raises(RotateError, match="ct-service") as caught:
        run(str(out), gateway=site)
    assert OLD_KEY not in str(caught.value)
    assert site.key == OLD_KEY
    assert site.log == []
    assert not out.exists()


def test_the_service_user_matches_the_bootstrap_constant() -> None:
    assert _bootstrap_constant("SERVICE_USER") == rotate.SERVICE_USER


def test_run_without_a_gateway_uses_the_frappe_gateway(
    site: FakeSite, out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rotate, "FrappeGateway", lambda: site)
    run(str(out))
    assert site.key != OLD_KEY


# -- the frappe adapter (fake frappe modules) --------------------------------


class _Conf(dict[str, Any]):
    """frappe's local.conf: a dict with attribute access."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


@pytest.fixture
def frappe_fake(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Registers fake frappe modules. `calls` records every call; `conf` is local.conf."""
    calls: list[tuple[str, Any]] = []
    conf = _Conf(encryption_key=OLD_KEY)

    def sql(query: str) -> list[tuple[str, str]]:
        calls.append(("sql", query))
        return [("User", "api_secret"), ("Email Account", "password")]

    def delete(doctype: str, filters: dict[str, Any]) -> None:
        calls.append(("delete", (doctype, filters)))

    def exists(doctype: str, name: str) -> str:
        calls.append(("exists", (doctype, name)))
        return name

    def set_value(doctype: str, name: str, field: str, value: str) -> None:
        calls.append(("set_value", (doctype, name, field, value)))

    def commit() -> None:
        calls.append(("commit", None))

    def clear_cache() -> None:
        calls.append(("clear_cache", None))

    def get_all(doctype: str, filters: dict[str, Any], pluck: str) -> list[str]:
        calls.append(("get_all", (doctype, filters, pluck)))
        return [ALICE, CAROL]

    def generate_hash(length: int) -> str:
        calls.append(("generate_hash", length))
        return "h" * length

    def update_site_config(key: str, value: str) -> None:
        calls.append(("update_site_config", (key, value)))

    def update_password(user: str, pwd: str) -> None:
        calls.append(("update_password", (user, pwd)))

    def set_encrypted_password(doctype: str, name: str, pwd: str, fieldname: str) -> None:
        calls.append(("set_encrypted_password", (doctype, name, pwd, fieldname)))

    frappe = ModuleType("frappe")
    frappe.local = SimpleNamespace(conf=conf)  # type: ignore[attr-defined]
    frappe.db = SimpleNamespace(  # type: ignore[attr-defined]
        sql=sql, delete=delete, exists=exists, set_value=set_value, commit=commit
    )
    frappe.get_all = get_all  # type: ignore[attr-defined]
    frappe.generate_hash = generate_hash  # type: ignore[attr-defined]
    frappe.clear_cache = clear_cache  # type: ignore[attr-defined]
    installer = ModuleType("frappe.installer")
    installer.update_site_config = update_site_config  # type: ignore[attr-defined]
    password = ModuleType("frappe.utils.password")
    password.update_password = update_password  # type: ignore[attr-defined]
    password.set_encrypted_password = set_encrypted_password  # type: ignore[attr-defined]
    for name, module in {
        "frappe": frappe,
        "frappe.installer": installer,
        "frappe.utils.password": password,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    return {"calls": calls, "conf": conf}


def test_the_frappe_gateway_reads_the_key_and_the_user_state(frappe_fake: dict[str, Any]) -> None:
    gateway = FrappeGateway()
    assert gateway.current_key() == OLD_KEY
    assert gateway.user_exists(SERVICE) is True
    assert gateway.users_with_api_key() == [ALICE, CAROL]
    assert ("get_all", ("User", {"api_key": ["is", "set"]}, "name")) in frappe_fake["calls"]


def test_the_frappe_gateway_lists_encrypted_fields_and_deletes_them(
    frappe_fake: dict[str, Any],
) -> None:
    gateway = FrappeGateway()
    assert gateway.encrypted_fields() == [("User", "api_secret"), ("Email Account", "password")]
    gateway.delete_encrypted()
    assert ("delete", ("__Auth", {"encrypted": 1})) in frappe_fake["calls"]


def test_the_frappe_gateway_sets_the_site_key_in_config_and_local_conf(
    frappe_fake: dict[str, Any],
) -> None:
    gateway = FrappeGateway()
    gateway.set_encryption_key("new-key")
    assert ("update_site_config", ("encryption_key", "new-key")) in frappe_fake["calls"]
    assert frappe_fake["conf"]["encryption_key"] == "new-key"
    assert gateway.current_key() == "new-key"


def test_the_frappe_gateway_reports_a_missing_key_as_none(frappe_fake: dict[str, Any]) -> None:
    del frappe_fake["conf"]["encryption_key"]
    assert FrappeGateway().current_key() is None


def test_the_frappe_gateway_sets_the_password_and_the_api_fields(
    frappe_fake: dict[str, Any],
) -> None:
    gateway = FrappeGateway()
    gateway.set_password("Administrator", "pw")
    gateway.set_api_key(ALICE, "key")
    gateway.set_api_secret(ALICE, "secret")
    assert ("update_password", ("Administrator", "pw")) in frappe_fake["calls"]
    assert ("set_value", ("User", ALICE, "api_key", "key")) in frappe_fake["calls"]
    assert (
        "set_encrypted_password",
        ("User", ALICE, "secret", "api_secret"),
    ) in frappe_fake["calls"]


def test_the_frappe_gateway_hashes_commits_and_clears_the_cache(
    frappe_fake: dict[str, Any],
) -> None:
    gateway = FrappeGateway()
    assert gateway.new_hash(15) == "h" * 15
    gateway.commit()
    gateway.clear_cache()
    assert ("generate_hash", 15) in frappe_fake["calls"]
    assert frappe_fake["calls"][-2:] == [("commit", None), ("clear_cache", None)]
