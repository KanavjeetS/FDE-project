"""Live checks of the sampler (Phase 3, task 3.17; spec section 5.2).

They need the BPI ontology built (`ont` holds `_src_system = 'bpi'` rows) and the planter's
data/work/plant_force.txt with its sidecar (task 3.15). A missing forced file fails the test: run
the planter first. Output goes to a temporary directory; the forced file is copied there.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from ct_loader import sample
from ct_loader.db import connect_loader
from ct_loader.settings import load as load_settings
from ct_loader.window import FY_FROM

Conn = psycopg.Connection[tuple[object, ...]]

# Gate 3.17: the goods receipts the manifest expects, counted directly in SQL with the same rules.
EXPECTED_GR_SQL = """
SELECT count(*)
FROM ont.goods_receipt AS g
JOIN ont.po_item AS i ON i.id = g.po_item_id
JOIN ont.purchase_order AS po ON po.id = i.purchase_order_id
JOIN ont.process_event AS ev ON ev._src_system = g._src_system
                            AND ev._src_record_id = g._src_record_id
WHERE po.id = ANY(%(po)s)
  AND ev.ts_quality = 'OK'
  AND g.posted_at >= %(fy_from)s AND g.posted_at < %(cutover)s
  AND (g.posted_at AT TIME ZONE 'UTC')::date >= po.order_date
  AND g.quantity IS NOT NULL AND g.quantity > 0
"""


@pytest.fixture
def loader() -> Iterator[Conn]:
    conn = connect_loader()
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    forced = sample.WORK_DIR / sample.FORCED_NAME
    sidecar = sample.WORK_DIR / sample.FORCED_SHA_NAME
    if not forced.exists() or not sidecar.exists():
        pytest.fail("data/work/plant_force.txt is missing: run the planter (task 3.15) first")
    shutil.copy(forced, tmp_path / sample.FORCED_NAME)
    shutil.copy(sidecar, tmp_path / sample.FORCED_SHA_NAME)
    return tmp_path


def _run(monkeypatch: pytest.MonkeyPatch, work: Path) -> int:
    monkeypatch.setattr(sample, "WORK_DIR", work)
    return sample.main(["--size", "1500"])


def _lines(work: Path) -> list[dict[str, object]]:
    text = (work / sample.JSONL_NAME).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def test_two_runs_give_the_same_sample_hash(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path
) -> None:
    assert _run(monkeypatch, work_dir) == 0
    first = (work_dir / sample.SHA_NAME).read_text(encoding="utf-8")
    assert _run(monkeypatch, work_dir) == 0
    second = (work_dir / sample.SHA_NAME).read_text(encoding="utf-8")
    assert first == second
    body = (work_dir / sample.JSONL_NAME).read_bytes()
    assert first.startswith(hashlib.sha256(body).hexdigest())


def test_every_forced_po_is_in_the_sample_and_there_is_no_marker(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path
) -> None:
    assert _run(monkeypatch, work_dir) == 0
    forced = frozenset(
        line.strip()
        for line in (work_dir / sample.FORCED_NAME).read_text(encoding="utf-8").splitlines()
        if line.strip()
    )
    lines = _lines(work_dir)
    keys = {str(line["po"]) for line in lines}
    assert forced <= keys
    assert all("forced" not in line for line in lines)
    assert len(lines) == 1500


def test_expected_goods_receipts_equal_a_direct_sql_count(
    monkeypatch: pytest.MonkeyPatch, work_dir: Path, loader: Conn
) -> None:
    assert _run(monkeypatch, work_dir) == 0
    lines = _lines(work_dir)
    keys = [str(line["po"]) for line in lines]
    expected = 0
    for line in lines:
        block = line["expected"]
        assert isinstance(block, dict)
        expected += int(block["gr"])
    settings = load_settings()
    row = loader.execute(
        EXPECTED_GR_SQL,
        {"po": keys, "fy_from": FY_FROM, "cutover": settings.cutover},
    ).fetchone()
    assert row is not None
    assert int(row[0]) == expected
