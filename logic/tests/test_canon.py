from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from ct_logic import paths
from ct_logic.canon import canonical, cents, iso, money, sha256_text
from ct_logic.types import END_OF_TIME, RULE_IDS, SEVERITY_RANK


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1.005", 101), ("-1.005", -101), ("0.004", 0)],
)
def test_cents_rounds_half_up(value: str, expected: int) -> None:
    assert cents(Decimal(value)) == expected


def test_cents_refuses_float() -> None:
    with pytest.raises(TypeError):
        cents(1.0)  # type: ignore[arg-type]


def test_money_has_two_decimals() -> None:
    assert money(Decimal("5")) == "5.00"
    assert money(Decimal("1234.5")) == "1234.50"
    assert money(None) is None


def test_iso_is_utc_with_z() -> None:
    assert iso(datetime(2018, 3, 5, 10, tzinfo=UTC)) == "2018-03-05T10:00:00Z"
    ist = timezone(timedelta(hours=5, minutes=30))
    assert iso(datetime(2018, 3, 5, 15, 30, tzinfo=ist)) == "2018-03-05T10:00:00Z"
    assert iso(None) is None


def test_iso_refuses_naive_datetime() -> None:
    with pytest.raises(ValueError):
        iso(datetime(2018, 3, 5, 10))


def test_canonical_sorts_keys_and_formats_decimals() -> None:
    assert canonical({"b": 1, "a": Decimal("2.5")}) == '{"a":"2.50","b":1}'


def test_canonical_converts_nested_values() -> None:
    obj = {
        "t": (datetime(2018, 3, 5, 10, tzinfo=UTC), date(2018, 3, 5)),
        "n": [None, True, "é"],
    }
    assert canonical(obj) == '{"n":[null,true,"é"],"t":["2018-03-05T10:00:00Z","2018-03-05"]}'


@pytest.mark.parametrize("obj", [1.5, {"a": [1.5]}, {1: "x"}, {"a": {1, 2}}])
def test_canonical_refuses_floats_and_unknown_types(obj: object) -> None:
    with pytest.raises(TypeError):
        canonical(obj)


def test_money_keeps_plain_notation_for_large_values() -> None:
    assert money(Decimal("1E+3")) == "1000.00"


def test_sha256_text() -> None:
    assert sha256_text("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_shared_constants() -> None:
    assert END_OF_TIME.isoformat() == "9999-12-31T23:59:59+00:00"
    assert RULE_IDS == ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "DQ1")
    assert SEVERITY_RANK == {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}


def test_paths_point_into_the_logic_package() -> None:
    assert (paths.LOGIC_ROOT / "pyproject.toml").is_file()
    assert paths.FEATURES_DIR == paths.LOGIC_ROOT / "features"
    assert paths.RULES_DIR == paths.LOGIC_ROOT / "rules"
    assert paths.CONFIG_DIR == paths.LOGIC_ROOT / "config"


def test_read_sql_reads_from_features_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "FEATURES_DIR", tmp_path)
    (tmp_path / "a_1.sql").write_text("SELECT 1", encoding="utf-8")
    assert paths.read_sql("a_1.sql") == "SELECT 1"


@pytest.mark.parametrize("name", ["../x.sql", "A.sql", "a.txt", "a.sql\n", "", "sub/a.sql"])
def test_read_sql_refuses_other_names(name: str) -> None:
    with pytest.raises(ValueError):
        paths.read_sql(name)
