"""Behaviour decided in ADR-13 from the triage review: deletions, XES attributes, timestamp flags.

Offline. Each test pins one decision so a later change to it has to change the test too. The
existing connector and DQ tests cover the rest of these modules.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.sharepoint import SharepointConnector
from ct_dataplane.connectors.xes_ocel import XesOcelConnector
from ct_dataplane.dq import FUTURE, PRE_2018, date_flags

ACL = ("group:finance",)
INGESTED = datetime(2026, 12, 8, tzinfo=UTC)
GRAPH_START = "https://graph.partner.test/v1.0/drives/b-syn/root/delta"
DELTA = "https://graph.partner.test/v1.0/drives/b-syn/root/delta?token=t"


def _resolve(host: str) -> list[str]:
    return ["93.184.216.34"]


def test_a_sharepoint_deletion_is_recorded_as_a_dead_letter_and_nothing_is_removed() -> None:
    page = json.dumps(
        {"value": [{"id": "item-9", "@removed": {"reason": "deleted"}}], "@odata.deltaLink": DELTA}
    ).encode()

    def transport(url: str) -> bytes:
        return page

    connector = SharepointConnector(
        GRAPH_START,
        load_id="load-1",
        ingested_at=INGESTED,
        resolve=_resolve,
        transport=transport,
        graph_host="graph.partner.test",
    )
    items = list(connector.read_incremental(None))
    assert len(items) == 1
    assert isinstance(items[0], RecordError)
    assert items[0].source_uri == "sharepoint/item-9"
    assert "removed at source; stored versions are kept" in items[0].error


def test_every_event_and_trace_attribute_of_a_xes_log_is_kept(tmp_path: Path) -> None:
    (tmp_path / "wide.xes").write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<log xmlns="http://www.xes-standard.org/">
  <trace>
    <string key="concept:name" value="PO-7"/>
    <string key="org:region" value="EU"/>
    <event>
      <string key="concept:name" value="Create"/>
      <date key="time:timestamp" value="2026-11-02T09:00:00.000+00:00"/>
      <string key="org:resource" value="buyer-1"/>
      <list key="ext:tags"><values><string value="a"/><string value="b"/></values></list>
    </event>
  </trace>
</log>
""",
        encoding="utf-8",
    )
    connector = XesOcelConnector(
        tmp_path, acl_principals=ACL, load_id="load-1", ingested_at=INGESTED
    )
    result = next(
        item
        for item in connector.read_incremental(None)
        if isinstance(item, ReadResult) and item.envelope.source_uri == "wide.xes"
    )
    payload = result.envelope.payload
    assert payload is not None
    trace = payload["traces"][0]  # type: ignore[index]
    assert trace["attributes"] == {"concept:name": "PO-7", "org:region": "EU"}
    event = trace["events"][0]
    assert event["attributes"] == {
        "concept:name": "Create",
        "time:timestamp": "2026-11-02T09:00:00.000+00:00",
        "org:resource": "buyer-1",
        "ext:tags": ["a", "b"],
    }


def test_a_date_before_2018_is_flagged_pre_2018() -> None:
    flags = date_flags({"when": "2017-12-31"}, "x:y", date(2026, 12, 8))
    assert [(flag.path, flag.ts_quality) for flag in flags] == [("when", PRE_2018)]


def test_a_date_after_the_load_day_is_flagged_future() -> None:
    flags = date_flags({"when": "2026-12-09"}, "x:y", date(2026, 12, 8))
    assert [(flag.path, flag.ts_quality) for flag in flags] == [("when", FUTURE)]


def test_the_load_day_itself_is_not_future_and_no_load_day_means_no_future_check() -> None:
    assert date_flags({"when": "2026-12-08"}, "x:y", date(2026, 12, 8)) == ()
    assert date_flags({"when": "2026-12-09"}, "x:y") == ()
