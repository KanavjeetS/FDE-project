"""Host tests for the masters projection (task 3.18, spec section 7.4, masters.py).

frappe is replaced by a small fake module, installed before masters is imported. The live check
is in tests/smoke/test_projection_live.py.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

FIXTURE = CT_HOOKS_ROOT / "tests" / "fixtures" / "input_min.jsonl"
PATCHED = ("ct_hooks.projection.masters", "ct_hooks.projection.bootstrap")


class FakeDoc:
    def __init__(self, store: FakeFrappe, values: dict[str, Any]) -> None:
        self.store = store
        self.values = values

    def insert(self, ignore_permissions: bool = False) -> FakeDoc:
        doctype = self.values["doctype"]
        # Frappe throttles User inserts (more than 60 a minute) unless an import is running.
        if doctype == "User" and not self.store.flags.in_import:
            self.store.throttled += 1
            if self.store.throttled > 1:
                raise RuntimeError("Throttled")
        self.store.inserted.append((doctype, self.values, bool(self.store.flags.in_import)))
        return self


class FakeDb:
    def __init__(self, store: FakeFrappe) -> None:
        self.store = store

    def exists(self, doctype: str, name: str) -> bool:
        return any(d == doctype and v.get("email") == name for d, v, _ in self.store.inserted)

    def get_value(self, doctype: str, filters: dict[str, Any], *_: Any, **__: Any) -> Any:
        name_field = "supplier_details" if doctype == "Supplier" else "item_name"
        for d, values, _ in self.store.inserted:
            if d == doctype and values.get("ct_source_key") == filters["ct_source_key"]:
                found = {"name": values["ct_source_key"], name_field: values[name_field]}
                return SimpleNamespace(**found)
        return None

    def set_value(self, *_: Any) -> None:
        raise AssertionError("no update expected")

    def commit(self) -> None:
        self.store.commits += 1


class FakeFrappe(ModuleType):
    def __init__(self) -> None:
        super().__init__("frappe")
        self.flags = SimpleNamespace(in_import=False)
        self.inserted: list[tuple[str, dict[str, Any], bool]] = []
        self.throttled = 0
        self.commits = 0
        self.db = FakeDb(self)

    def get_doc(self, values: dict[str, Any]) -> FakeDoc:
        return FakeDoc(self, values)


@pytest.fixture
def fake() -> Iterator[FakeFrappe]:
    stub = FakeFrappe()
    saved = sys.modules.get("frappe")
    sys.modules["frappe"] = stub
    for name in PATCHED:
        sys.modules.pop(name, None)
    # bootstrap imports frappe submodules; masters needs only its three names.
    bootstrap = ModuleType("ct_hooks.projection.bootstrap")
    bootstrap.__dict__.update(COMPANY="companyID_0000", ITEM_GROUP="BPI", SUPPLIER_GROUP="BPI")
    sys.modules["ct_hooks.projection.bootstrap"] = bootstrap
    try:
        yield stub
    finally:
        if saved is None:
            sys.modules.pop("frappe", None)
        else:
            sys.modules["frappe"] = saved
        for name in PATCHED:
            sys.modules.pop(name, None)


def _masters() -> Any:
    return importlib.import_module("ct_hooks.projection.masters")


def test_users_are_created_as_an_import_so_frappe_does_not_throttle(fake: FakeFrappe) -> None:
    result = _masters().run(str(FIXTURE))
    users = [entry for entry in fake.inserted if entry[0] == "User"]
    assert users, "the fixture has document owners"
    assert all(in_import for _, _, in_import in users)
    assert result["by_kind"]["users"]["created"] == len(users)


def test_the_import_flag_is_restored_after_the_run(fake: FakeFrappe) -> None:
    _masters().run(str(FIXTURE))
    assert fake.flags.in_import is False


def test_the_import_flag_is_restored_when_a_user_insert_fails(
    fake: FakeFrappe, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(self: FakeDoc, ignore_permissions: bool = False) -> FakeDoc:
        raise RuntimeError("insert failed")

    monkeypatch.setattr(FakeDoc, "insert", boom)
    with pytest.raises(RuntimeError, match="insert failed"):
        _masters().run(str(FIXTURE))
    assert fake.flags.in_import is False


def test_a_second_run_creates_nothing(fake: FakeFrappe) -> None:
    masters = _masters()
    first = masters.run(str(FIXTURE))
    second = masters.run(str(FIXTURE))
    assert first["created"] > 0
    assert second["created"] == 0
    assert second["unchanged"] == first["created"]
