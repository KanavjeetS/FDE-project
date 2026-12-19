"""Rotation of a learner site's secrets (task 3.20, spec section 9.3, rotate.py).

Run inside the backend container by reset_learner.sh, after the restore:
    bench --site <site> execute ct_hooks.projection.rotate.run --kwargs '{"out_path": "..."}'

A restored site carries the golden site's encryption_key and secrets, so each learner site rotates
them: a new encryption_key in the site config, every encrypted __Auth row deleted (unreadable under
the new key), a new Administrator password, and a new api_key and api_secret for the service user
and for every User that had an api_key. The new values go to out_path (mode 0600) and nowhere
else. The return value, the logs and the error messages hold counts, names and fingerprints only.

fingerprint() returns the first 12 hex digits of sha256(encryption_key), so two sites can be shown
to hold different keys without either key being shown. A site with no encryption_key (ERPNext writes
it only when the first encrypted value is stored, so a golden site may have none) returns "none".
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import secrets
import string
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Protocol

# Equal to bootstrap.SERVICE_USER; bootstrap imports frappe, so the value is repeated here and a
# host test compares the two.
SERVICE_USER: Final[str] = "ct-service@ct.localhost"
ADMIN_USER: Final[str] = "Administrator"
SITE_CONFIG_KEY: Final[str] = "encryption_key"
PASSWORD_LENGTH: Final[int] = 32
PASSWORD_ALPHABET: Final[str] = string.ascii_letters + string.digits
API_HASH_LENGTH: Final[int] = 15
FINGERPRINT_LENGTH: Final[int] = 12
KEY_BYTES: Final[int] = 32


class RotateError(RuntimeError):
    """The site cannot be rotated as it is. The message names the cause and holds no secret."""


class Gateway(Protocol):
    """The frappe calls of the rotation. FrappeGateway is the real one."""

    def current_key(self) -> str | None: ...
    def set_encryption_key(self, key: str) -> None: ...
    def encrypted_fields(self) -> list[tuple[str, str]]: ...
    def delete_encrypted(self) -> None: ...
    def user_exists(self, name: str) -> bool: ...
    def users_with_api_key(self) -> list[str]: ...
    def set_password(self, user: str, password: str) -> None: ...
    def set_api_key(self, user: str, api_key: str) -> None: ...
    def set_api_secret(self, user: str, api_secret: str) -> None: ...
    def new_hash(self, length: int) -> str: ...
    def commit(self) -> None: ...
    def clear_cache(self) -> None: ...


def new_encryption_key() -> str:
    """Same format as cryptography's Fernet.generate_key(): 32 random bytes, URL-safe base64."""
    return base64.urlsafe_b64encode(secrets.token_bytes(KEY_BYTES)).decode("ascii")


def new_password() -> str:
    return "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(PASSWORD_LENGTH))


def fingerprint_of(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:FINGERPRINT_LENGTH]


def write_secrets(out_path: str | Path, values: Mapping[str, str]) -> None:
    """Write the secrets as JSON, created with mode 0600. An existing file is cut to 0600 too."""
    payload = json.dumps(dict(values), sort_keys=True).encode("utf-8")
    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        if hasattr(os, "fchmod"):
            os.fchmod(handle.fileno(), 0o600)
        handle.write(payload)


def rotate(gateway: Gateway, out_path: str | Path) -> dict[str, Any]:
    """Rotate the site's secrets in the order of spec section 9.3 and write the new ones."""
    if not gateway.user_exists(SERVICE_USER):
        raise RotateError(f"service user {SERVICE_USER} is missing: run the bootstrap first")
    key = new_encryption_key()
    gateway.set_encryption_key(key)
    deleted = Counter(f"{doctype}.{field}" for doctype, field in gateway.encrypted_fields())
    gateway.delete_encrypted()
    password = new_password()
    gateway.set_password(ADMIN_USER, password)
    users = sorted({SERVICE_USER, *gateway.users_with_api_key()})
    issued: dict[str, tuple[str, str]] = {}
    for user in users:
        api_key = gateway.new_hash(API_HASH_LENGTH)
        api_secret = gateway.new_hash(API_HASH_LENGTH)
        gateway.set_api_key(user, api_key)
        gateway.set_api_secret(user, api_secret)
        issued[user] = (api_key, api_secret)
    gateway.commit()
    gateway.clear_cache()
    service_key, service_secret = issued[SERVICE_USER]
    write_secrets(
        out_path,
        {
            "ADMIN_PASSWORD": password,
            "API_KEY": service_key,
            "API_SECRET": service_secret,
        },
    )
    return {
        "rotated_users": len(users),
        "deleted_encrypted": dict(sorted(deleted.items())),
        "key_fingerprint": fingerprint_of(key),
    }


NO_KEY_FINGERPRINT: Final[str] = "none"


def fingerprint(gateway: Gateway | None = None) -> str:
    """Fingerprint of the current encryption_key, or "none" when the site has no key.

    "none" is not 12 hex digits, so it never equals a real fingerprint. The live test calls it
    through bench.
    """
    active: Gateway = gateway if gateway is not None else FrappeGateway()
    key = active.current_key()
    if not key:
        return NO_KEY_FINGERPRINT
    return fingerprint_of(key)


def _frappe() -> Any:
    return importlib.import_module("frappe")


class FrappeGateway:
    """The Gateway over frappe. Runs inside the backend container only."""

    def current_key(self) -> str | None:
        key = _frappe().local.conf.get(SITE_CONFIG_KEY)
        return str(key) if key else None

    def set_encryption_key(self, key: str) -> None:
        importlib.import_module("frappe.installer").update_site_config(SITE_CONFIG_KEY, key)
        _frappe().local.conf.encryption_key = key

    def encrypted_fields(self) -> list[tuple[str, str]]:
        rows = _frappe().db.sql("SELECT `doctype`, `fieldname` FROM `__Auth` WHERE `encrypted` = 1")
        return [(str(doctype), str(field)) for doctype, field in rows]

    def delete_encrypted(self) -> None:
        _frappe().db.delete("__Auth", {"encrypted": 1})

    def user_exists(self, name: str) -> bool:
        return bool(_frappe().db.exists("User", name))

    def users_with_api_key(self) -> list[str]:
        names = _frappe().get_all("User", filters={"api_key": ["is", "set"]}, pluck="name")
        return [str(name) for name in names]

    def set_password(self, user: str, password: str) -> None:
        importlib.import_module("frappe.utils.password").update_password(user, password)

    def set_api_key(self, user: str, api_key: str) -> None:
        _frappe().db.set_value("User", user, "api_key", api_key)

    def set_api_secret(self, user: str, api_secret: str) -> None:
        importlib.import_module("frappe.utils.password").set_encrypted_password(
            "User", user, api_secret, fieldname="api_secret"
        )

    def new_hash(self, length: int) -> str:
        return str(_frappe().generate_hash(length=length))

    def commit(self) -> None:
        _frappe().db.commit()

    def clear_cache(self) -> None:
        _frappe().clear_cache()


def run(out_path: str | Path, gateway: Gateway | None = None) -> dict[str, Any]:
    """The bench entry point: rotate this site and write the new secrets to out_path."""
    active: Gateway = gateway if gateway is not None else FrappeGateway()
    return rotate(active, out_path)
