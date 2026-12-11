"""The ontology key format (Phase 2, task 2.11; ADR-16 input).

A key is <prefix>.<source>.<natural>, for example inv.fixture.000001. The separator is '.'
because OpenFGA rejects ':' and '#' in object ids (probed 12 Dec 2026, owner decision). A key is
split on its first two dots: the prefix and the source contain no dot, the natural part may
contain dots.
"""

from __future__ import annotations

import pytest

from ct_dataplane.bridge.keys import KEY_RE, make_key, split_key


def test_make_key_and_split_key_round_trip() -> None:
    key = make_key("inv", "fixture", "000001")
    assert key == "inv.fixture.000001"
    assert split_key(key) == ("inv", "fixture", "000001")


def test_a_natural_part_with_dots_round_trips() -> None:
    made = make_key("exc", "r1", "inv.bpi.123")
    assert made == "exc.r1.inv.bpi.123"
    assert split_key(made) == ("exc", "r1", "inv.bpi.123")


@pytest.mark.parametrize("natural", ["a:b", "a#b", "a b", "a/b", "café", "x:y#z w"])
def test_a_colon_or_hash_in_the_natural_part_is_replaced_so_it_never_appears(natural: str) -> None:
    key = make_key("inv", "fixture", natural)
    assert ":" not in key
    assert "#" not in key
    assert KEY_RE.fullmatch(key), key


def test_the_replacement_keeps_the_allowed_characters() -> None:
    assert make_key("org", "ct", "acme_ltd@x.y-z") == "org.ct.acme_ltd@x.y-z"
    assert make_key("inv", "fixture", "a:b") == "inv.fixture.a-b"


def test_a_key_longer_than_200_characters_is_refused() -> None:
    with pytest.raises(ValueError, match="200"):
        make_key("inv", "fixture", "x" * 200)


def test_an_unknown_prefix_is_refused() -> None:
    with pytest.raises(ValueError, match="prefix"):
        make_key("xyz", "fixture", "1")


@pytest.mark.parametrize("source", ["", "fix.ture", "Fixture", "fix:ture"])
def test_a_bad_source_is_refused(source: str) -> None:
    with pytest.raises(ValueError, match="source"):
        make_key("inv", source, "1")


def test_an_empty_natural_part_is_refused() -> None:
    with pytest.raises(ValueError, match="natural"):
        make_key("inv", "fixture", "")


def test_the_key_regex_accepts_the_dot_form_and_rejects_the_colon_form() -> None:
    assert KEY_RE.fullmatch("org.ct.fixture")
    assert KEY_RE.fullmatch("po.fixture.000001")
    assert not KEY_RE.fullmatch("inv:fixture:000001")
    assert not KEY_RE.fullmatch("inv.fixture.a#b")
    assert not KEY_RE.fullmatch("inv.fixture.a:b")


def test_split_key_refuses_an_old_style_colon_key() -> None:
    with pytest.raises(ValueError):
        split_key("inv:fixture:000001")
