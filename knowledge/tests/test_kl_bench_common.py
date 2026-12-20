"""Task 8.9: the pure helpers of the knowledge benchmark (bench/common.py).

No database and no model: questions from a temporary file, document ids from a temporary corpus,
scopes from a temporary principals map.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import pytest

from ct_knowledge.auth import UserAccess
from ct_knowledge.bench.common import (
    CENT,
    POOL,
    K,
    Question,
    build_doc_map,
    doc_key,
    load_questions,
    mean,
    naive_total,
    password_envs,
    percentile,
    scope_for,
    vendor_key,
)


def _question_row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "id": "Q31",
        "question": "What is the total open invoice value in EUR for vendorID_0457?",
        "kind": "structured",
        "expected_doc_ids": [],
        "expected_value": "47006.00",
        "users": {"allowed": ["ct-buyer"], "denied": ["ct-nobody"]},
    }
    row.update(overrides)
    return row


def test_constants_match_the_plan_rows() -> None:
    assert K == 10
    assert POOL == 50
    assert Decimal("0.01") == CENT


def test_load_questions_reads_every_row_and_skips_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "questions.jsonl"
    rows = [
        _question_row(),
        _question_row(
            id="Q01",
            question="Which documents mention vendorID_0457?",
            kind="unstructured",
            expected_doc_ids=["DOC-000123"],
            expected_value=None,
        ),
    ]
    path.write_text("\n".join([json.dumps(rows[0]), "", json.dumps(rows[1]), "   "]), "utf-8")

    questions = load_questions(path)

    assert [q.id for q in questions] == ["Q31", "Q01"]
    structured = questions[0]
    assert structured.kind == "structured"
    assert structured.expected_value == Decimal("47006.00")
    assert structured.expected_docs == ()
    assert structured.allowed == frozenset({"ct-buyer"})
    assert structured.denied == frozenset({"ct-nobody"})
    assert questions[1].expected_docs == ("DOC-000123",)
    assert questions[1].expected_value is None


def test_load_questions_quantises_the_value_to_cents_half_up(tmp_path: Path) -> None:
    path = tmp_path / "questions.jsonl"
    path.write_text(json.dumps(_question_row(expected_value="12.345")) + "\n", "utf-8")

    (question,) = load_questions(path)

    assert question.expected_value == Decimal("12.35")


def test_load_questions_treats_a_missing_expected_docs_list_as_empty(tmp_path: Path) -> None:
    row = _question_row()
    del row["expected_doc_ids"]
    path = tmp_path / "questions.jsonl"
    path.write_text(json.dumps(row) + "\n", "utf-8")

    (question,) = load_questions(path)

    assert question.expected_docs == ()


def test_percentile_is_nearest_rank_and_none_when_empty() -> None:
    values = [float(v) for v in range(1, 11)]

    assert percentile([], 50) is None
    assert percentile(values, 50) == 5.0
    assert percentile(values, 95) == 10.0
    assert percentile(values, 0) == 1.0
    assert percentile([3.0, 1.0, 2.0], 50) == 2.0


def test_percentile_rounds_to_milliseconds() -> None:
    assert percentile([0.12345678], 50) == 0.123


def test_mean_rounds_to_four_places_and_is_none_when_empty() -> None:
    assert mean([]) is None
    assert mean([1.0, 0.0]) == 0.5
    assert mean([1.0, 2.0, 2.0]) == 1.6667


def test_vendor_key_reads_the_code_as_document_text_writes_it() -> None:
    assert vendor_key("What is the total for vendorID_0457?") == "vendor_0457"
    assert vendor_key("VENDORID_12 invoices") == "vendor_12"
    assert vendor_key("no supplier named here") is None


def test_naive_total_sums_only_the_passages_of_the_named_vendor() -> None:
    texts = [
        "Invoice for vendor_0457, total EUR 1,200.50 due",
        "Other supplier vendor_0001 EUR 999.00",
        r"Also vendor_0457 \EUR 10",
    ]

    total = naive_total(texts, "What is the total open invoice value for vendorID_0457?")

    assert total == Decimal("1210.50")


def test_naive_total_without_a_vendor_sums_every_passage() -> None:
    assert naive_total(["EUR 5", "EUR 2.5"], "What is the total?") == Decimal("7.50")


def test_naive_total_of_no_passages_is_zero() -> None:
    assert naive_total([], "What is the total?") == Decimal("0.00")


def test_scope_for_builds_the_principals_the_server_would() -> None:
    users = {
        "ct-buyer": UserAccess(groups=frozenset({"group:procurement"}), roles=frozenset({"buyer"}))
    }

    scope = scope_for("ct-buyer", users)

    assert scope.username == "ct-buyer"
    assert scope.principals == frozenset({"user:ct-buyer", "role:buyer", "group:procurement"})


def test_scope_for_an_unknown_user_fails_loudly() -> None:
    with pytest.raises(KeyError):
        scope_for("ct-nobody-here", {})


def test_password_envs_maps_each_user_to_its_env_name_only(tmp_path: Path) -> None:
    path = tmp_path / "ct-test-users.json"
    path.write_text(
        json.dumps({"users": [{"username": "ct-buyer", "passwordEnv": "CT_PW_BUYER"}]}),
        "utf-8",
    )

    assert password_envs(path) == {"ct-buyer": "CT_PW_BUYER"}


def test_build_doc_map_takes_ids_from_uris_then_from_files(tmp_path: Path) -> None:
    (tmp_path / "files" / "txt").mkdir(parents=True)
    prose = b"Doc: DOC-000777\nBody text of a prose document."
    (tmp_path / "files" / "txt" / "a.md").write_bytes(prose)
    (tmp_path / "docs").mkdir()
    scan = b"%PDF-1.4 scan bytes"
    (tmp_path / "docs" / "DOC-000888.pdf").write_bytes(scan)
    (tmp_path / "files" / "txt" / "plain.md").write_bytes(b"no header and no id")
    (tmp_path / "db").mkdir()
    cdc = b'{"lsn": "0/1", "op": "insert"}'
    (tmp_path / "db" / "changes.jsonl").write_bytes(cdc)
    (tmp_path / "sharepoint" / "delta").mkdir(parents=True)
    (tmp_path / "sharepoint" / "delta" / "page.json").write_bytes(b"{}")
    (tmp_path / "acl.jsonl").write_bytes(b"{}")

    locations = [("uri-hash", "enterprise/s3/DOC-000123.pdf"), ("other", "enterprise/x/y.md")]
    mapping = build_doc_map(locations, tmp_path)

    assert mapping["uri-hash"] == "DOC-000123"
    assert "other" not in mapping
    assert mapping[hashlib.sha256(prose).hexdigest()] == "DOC-000777"
    assert mapping[hashlib.sha256(scan).hexdigest()] == "DOC-000888"
    assert hashlib.sha256(b"no header and no id").hexdigest() not in mapping
    assert hashlib.sha256(cdc).hexdigest() not in mapping
    assert hashlib.sha256(b"{}").hexdigest() not in mapping


def test_build_doc_map_without_a_corpus_folder_uses_the_locations_only(tmp_path: Path) -> None:
    mapping = build_doc_map([("h1", "enterprise/s3/DOC-000001.md")], tmp_path / "missing")

    assert mapping == {"h1": "DOC-000001"}


def test_doc_key_maps_known_hashes_and_hides_unknown_ones() -> None:
    assert doc_key("abc", {"abc": "DOC-000001"}) == "DOC-000001"
    assert doc_key("zzz", {}) == "hash:zzz"


def test_question_dataclass_is_frozen() -> None:
    question = Question(
        id="Q01",
        text="t",
        kind="unstructured",
        expected_docs=("DOC-000001",),
        expected_value=None,
        allowed=frozenset({"ct-buyer"}),
        denied=frozenset(),
    )
    with pytest.raises(AttributeError):
        question.id = "Q02"  # type: ignore[misc]
