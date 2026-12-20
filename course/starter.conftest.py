"""Starter conftest: a module you have not built yet is a skip, not a collection error.

The starter ships the provided code and writes a stub for each module you build. Importing a stub
raises NotImplementedError("TODO(learner): ..."). Pytest reports that at collection as an error,
which would stop `make test` before it runs anything. This hook turns that one error into a skip
with the reason "learner TODO", so the run finishes and shows what is still open.

A stub that raises while a test runs is still a failure: that test covers code you own.
"""

from __future__ import annotations

from typing import Any

import pytest

LEARNER_TODO = "TODO(learner)"

# Deselected in the starter: it checks grants on the learner's own ontology tables, which the
# learner builds in week 3, so it cannot pass before then. pytest shows only the deselected count.
DESELECTED_NODEIDS = frozenset(
    {
        "tests/infra/test_foundry_auth.py::test_the_grant_list_is_the_35_bridged_pack_tables",
    }
)


def pytest_collection_modifyitems(config: Any, items: list[Any]) -> None:
    dropped = [item for item in items if item.nodeid in DESELECTED_NODEIDS]
    if not dropped:
        return
    config.hook.pytest_deselected(items=dropped)
    items[:] = [item for item in items if item.nodeid not in DESELECTED_NODEIDS]


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector: Any) -> Any:
    outcome = yield
    report = outcome.get_result()
    if report.outcome != "failed" or report.longrepr is None:
        return
    text = str(report.longrepr)
    if LEARNER_TODO not in text or "NotImplementedError" not in text:
        return
    report.outcome = "skipped"
    report.longrepr = (str(collector.path), 0, "Skipped: learner TODO: not built yet")
