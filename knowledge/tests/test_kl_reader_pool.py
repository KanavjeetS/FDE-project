"""Pool configuration is opt-in, bounded and refuses invalid configuration before opening a DB."""

from __future__ import annotations

from typing import Any

import pytest

from ct_knowledge.answer import ConfigError
from ct_knowledge.read_pool import _configure, make_reader_pool


@pytest.mark.parametrize("values", [{}, {"KL_READER_POOL_SIZE": "0"}])
def test_default_is_no_pool_and_needs_no_passphrase(values: dict[str, str]) -> None:
    assert make_reader_pool(values) is None


@pytest.mark.parametrize("size", ["-1", "17", "many", ""])
def test_misconfigured_pool_bound_is_rejected(size: str) -> None:
    with pytest.raises(ConfigError, match="0 to 16"):
        make_reader_pool({"KL_READER_POOL_SIZE": size})


@pytest.mark.parametrize("row", [(True,), None])
def test_pool_rejects_elevated_or_unknown_login(row: Any) -> None:
    class Conn:
        def execute(self, statement: str) -> Any:
            assert "session_user" in statement
            return self

        def fetchone(self) -> Any:
            return row

    with pytest.raises(RuntimeError, match="unprivileged application login"):
        _configure(Conn())
