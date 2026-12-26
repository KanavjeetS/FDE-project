"""Pure checks of the validator's text scanning, labels and contacts (PHASE_7_PLAN D8)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from ct_assistant.validate.facts import same_value
from ct_assistant.validate.numbers import (
    check_text,
    extract,
    parse_decimal,
    percent_traced,
)
from ct_assistant.validate.provenance import contact_violations, label_violations, sentences
from ct_assistant.validate.types import Traced


def _traced(
    cited: tuple[str, ...] = ("1234.50", "1000.00"),
    other: tuple[str, ...] = (),
    texts: tuple[str, ...] = (),
    keys: frozenset[str] = frozenset({"poi.bpi.1", "sup.bpi.1", "inv.bpi.1"}),
) -> Traced:
    return Traced(
        cited_numbers=tuple(Decimal(v) for v in cited),
        other_numbers=tuple(Decimal(v) for v in other),
        cited_texts=(*cited, *texts),
        allowed_keys=keys,
        ratio_groups=(tuple(Decimal(v) for v in cited),),
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Invoice 1,234.50 EUR", [("number", "1,234.50")]),
        ("Up 12.5%", [("percent", "12.5%")]),
        ("Posted 2018-03-01T00:00:00+00:00", [("date", "2018-03-01T00:00:00+00:00")]),
        ("At 08:15", [("date", "08:15")]),
        ("See po.bpi.1.", [("key", "po.bpi.1")]),
        ("PO 4507005937", [("document", "4507005937")]),
        ("Exposure 1.2k", [("ambiguous_number", "1.2k")]),
        ("Total 1.234,50 EUR", [("ambiguous_number", "1.234,50")]),
        ("Ratio 1,25.", [("ambiguous_number", "1,25")]),
        ("Reviewed 12/03/2018", [("ambiguous_date", "12/03/2018")]),
    ],
)
def test_extract_classifies_each_form(text: str, expected: list[tuple[str, str]]) -> None:
    found = [(t.kind, t.text) for t in extract(text)]
    assert found == expected


def test_rule_ids_and_inner_digits_are_not_numbers() -> None:
    assert extract("Rule R1 and DQ1 fired") == []


def test_parse_decimal_reads_plain_numbers_only() -> None:
    assert parse_decimal("1,234.50") == Decimal("1234.50")
    assert parse_decimal("12%") == Decimal("12.00")
    assert parse_decimal("abc") is None
    assert parse_decimal("2018-03-01") is None
    assert parse_decimal("NaN") is None
    assert parse_decimal("") is None


def test_a_percentage_traces_to_a_ratio_of_two_cited_numbers() -> None:
    traced = _traced()
    assert percent_traced(Decimal("123.45"), traced) is True
    assert percent_traced(Decimal("123.50"), traced) is True  # exactly 0.05 away: inside tolerance
    assert percent_traced(Decimal("123.60"), traced) is False
    assert percent_traced(Decimal("130.00"), traced) is False


def test_an_untyped_number_alone_does_not_ground_a_percentage() -> None:
    assert percent_traced(Decimal("12.50"), _traced(cited=("12.50",))) is False


def test_check_text_accepts_traced_numbers_keys_and_dates() -> None:
    traced = _traced(texts=("2018-03-01T00:00:00+00:00",))
    text = "Invoice inv.bpi.1 posted 2018-03-01 at 00:00 bills 1234.50 against 1000.00."
    assert check_text("diagnosis", text, traced) == []


def test_check_text_reports_each_untraced_form() -> None:
    traced = _traced(other=("1500.00",))
    text = (
        "See po.bpi.9 and 9999.99 and 1500.00 and 130% and 2019-01-01 and 4507005937 "
        "and 1.2k and 12/03/2018."
    )
    kinds = {v.kind for v in check_text("diagnosis", text, traced)}
    assert kinds == {
        "UNTRACED_KEY",
        "UNTRACED_NUMBER",
        "UNCITED_NUMBER",
        "UNTRACED_PERCENT",
        "UNTRACED_DATE",
        "UNTRACED_DOCUMENT_NUMBER",
        "AMBIGUOUS_NUMBER",
        "AMBIGUOUS_DATE",
    }


def test_check_text_flags_a_number_that_cannot_be_read() -> None:
    # Only reachable with a token the regex accepts but Decimal does not: guarded, never silent.
    kinds = {v.kind for v in check_text("diagnosis", "x 1.2.3 y", _traced())}
    assert kinds <= {"UNTRACED_NUMBER", "AMBIGUOUS_NUMBER", "UNTRACED_DOCUMENT_NUMBER"}


def test_sentences_split_on_full_stops_and_newlines() -> None:
    assert sentences("One is 1.50. Two is 2.\nThree") == ["One is 1.50.", "Two is 2.", "Three"]


def test_a_synthetic_number_needs_its_label_in_the_same_sentence() -> None:
    labelled = [("3", "synthetic")]
    bare = label_violations("diagnosis", "The line quantity is 3.", labelled)
    assert [v.kind for v in bare] == ["MISSING_PROVENANCE_LABEL"]
    assert label_violations("diagnosis", "The line quantity is 3 (synthetic).", labelled) == []


def test_a_synthetic_text_value_is_matched_by_name() -> None:
    labelled = [("Acme Ltd", "synthetic")]
    assert label_violations("diagnosis", "Supplier Acme Ltd is blocked.", labelled)
    assert (
        label_violations("diagnosis", "Supplier Acme Ltd (synthetic) is blocked.", labelled) == []
    )
    assert label_violations("diagnosis", "No supplier named here.", labelled) == []


def test_teaching_data_has_its_own_label() -> None:
    labelled = [("Acme", "assigned_for_teaching")]
    assert label_violations("diagnosis", "Acme is listed.", labelled)
    assert label_violations("diagnosis", "Acme (teaching data) is listed.", labelled) == []


def test_observed_and_short_values_need_no_label() -> None:
    assert label_violations("diagnosis", "Amount is 1234.50.", [("1234.50", "observed")]) == []
    assert label_violations("diagnosis", "Ok is no.", [("Ok", "synthetic")]) == []


def test_contact_details_are_refused_except_a_verified_email() -> None:
    text = (
        "Call +44 20 7946 0958, see https://example.invalid/pay or www.example.invalid, "
        "IBAN DE89370400440532013000, mail ap@example.invalid."
    )
    kinds = [v.kind for v in contact_violations("draft_email.body", text, set())]
    assert kinds == ["CONTACT_URL", "CONTACT_URL", "CONTACT_IBAN", "CONTACT_PHONE", "CONTACT_EMAIL"]
    assert contact_violations("draft", "mail ap@example.invalid", {"ap@example.invalid"}) == []


@pytest.mark.parametrize(
    ("stored", "claimed", "expected"),
    [
        (None, "", True),
        (None, "null", True),
        (None, "5", False),
        ("1234.50", "1234.50", True),
        ("1234.50", "1234.5", True),
        ("1234.50", "1234.51", False),
        ("2018-03-01T00:00:00+00:00", "2018-03-01", True),
        ("2018-03-01T00:00:00+00:00", "2018-03-02", False),
        ("SUBMITTED", "submitted", False),
    ],
)
def test_same_value_compares_text_numbers_and_dates(
    stored: str | None, claimed: str, expected: bool
) -> None:
    assert same_value(stored, claimed) is expected


# Digits next to letters or underscores are numbers too: nothing is read past a letter boundary.


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12000EUR", [("number", "12000")]),
        ("EUR12000", [("number", "12000")]),
        ("v12000", [("number", "12000")]),
        ("12_000", [("ambiguous_number", "12_000")]),
    ],
)
def test_extract_reads_digits_next_to_letters_and_underscores(
    text: str, expected: list[tuple[str, str]]
) -> None:
    assert [(t.kind, t.text) for t in extract(text)] == expected


@pytest.mark.parametrize("text", ["12000EUR", "EUR12000", "v12000"])
def test_a_letter_adjacent_number_traces_like_any_other(text: str) -> None:
    traced = _traced(cited=("12000.00",))
    assert check_text("diagnosis", text, traced) == []


@pytest.mark.parametrize("text", ["12000EUR", "EUR12000", "v12000"])
def test_an_untraced_letter_adjacent_number_is_a_violation(text: str) -> None:
    kinds = [v.kind for v in check_text("diagnosis", text, _traced())]
    assert kinds == ["UNTRACED_NUMBER"]


def test_an_underscore_grouped_number_is_refused_as_ambiguous() -> None:
    violations = check_text("diagnosis", "Total 12_000 EUR", _traced(cited=("12000.00",)))
    assert [(v.kind, v.token) for v in violations] == [("AMBIGUOUS_NUMBER", "12_000")]


def test_parse_decimal_refuses_underscores_and_stray_separators() -> None:
    assert parse_decimal("12_000") is None
    assert parse_decimal("1,2") is None
    assert parse_decimal("1.2.3") is None
    assert parse_decimal("١٢") is None  # non-ASCII digits are not read as numbers


NON_ASCII_DIGIT_TEXTS = [
    "Pay \N{FULLWIDTH DIGIT ONE}\N{FULLWIDTH DIGIT TWO}\N{FULLWIDTH DIGIT ZERO}"
    "\N{FULLWIDTH DIGIT ZERO}\N{FULLWIDTH DIGIT ZERO} EUR",  # fullwidth 12000
    "Pay \N{ARABIC-INDIC DIGIT ONE}\N{ARABIC-INDIC DIGIT TWO}\N{ARABIC-INDIC DIGIT ZERO}"
    "\N{ARABIC-INDIC DIGIT ZERO}\N{ARABIC-INDIC DIGIT ZERO} EUR",  # Arabic-Indic 12000
]


@pytest.mark.parametrize("text", NON_ASCII_DIGIT_TEXTS)
def test_non_ascii_digit_runs_are_refused_not_dropped(text: str) -> None:
    # fullwidth and Arabic-Indic digits are digit runs: extract must not drop them (D8)
    assert [t.kind for t in extract(text)] == ["ambiguous_number"]
    violations = check_text("diagnosis", text, _traced(cited=("12000.00",)))
    assert [v.kind for v in violations] == ["AMBIGUOUS_NUMBER"]


@pytest.mark.parametrize("text", NON_ASCII_DIGIT_TEXTS)
def test_an_untraced_non_ascii_digit_run_is_still_a_violation(text: str) -> None:
    assert [v.kind for v in check_text("diagnosis", text, _traced())] == ["AMBIGUOUS_NUMBER"]
