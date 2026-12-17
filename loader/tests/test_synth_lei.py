"""Synthetic LEI core (Phase 3, task 3.9 B7; spec §2.5, §2.7). Pure functions only.

The GLEIF scan and the entity plan are tested in test_synth_gleif.py on fixture zips; the SQL
writes are exercised by tests/smoke/test_synth_live.py (task C1).
"""

from __future__ import annotations

import re
from collections import Counter

from ct_loader.synth import lei

SEED = "20261213"
LEI_SHAPE = re.compile(r"^CTSY00[0-9A-Z]{12}[0-9]{2}$")


def _iso_number(text: str) -> int:
    """An independent ISO 7064 conversion: a digit stays one digit, a letter is its value (A=10)."""
    return int("".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in text))


def test_the_check_digits_of_a_hand_checked_body_match_an_independent_computation() -> None:
    body = "CTSY00000000000001"
    expected = 98 - (_iso_number(body + "00") % 97)
    assert lei.lei_check_digits(body) == f"{expected:02d}"


def test_a_generated_lei_has_the_pinned_shape_and_passes_the_mod_97_check() -> None:
    for i in range(1000):
        value = lei.make_lei(SEED, f"sup.bpi.S{i:04d}", 0)
        assert LEI_SHAPE.fullmatch(value), value
        assert lei.lei_valid(value)
        assert _iso_number(value) % 97 == 1


def test_a_changed_check_digit_is_not_valid() -> None:
    value = lei.make_lei(SEED, "sup.bpi.S0001", 0)
    flipped = value[:-1] + ("0" if value[-1] != "0" else "1")
    assert not lei.lei_valid(flipped)


def test_attempts_of_one_entity_differ_and_are_deterministic() -> None:
    attempts = [lei.make_lei(SEED, "sup.bpi.X", a) for a in range(3)]
    assert len(set(attempts)) == 3
    assert attempts == [lei.make_lei(SEED, "sup.bpi.X", a) for a in range(3)]


def test_the_seed_changes_the_lei() -> None:
    assert lei.make_lei(SEED, "sup.bpi.X", 0) != lei.make_lei("7", "sup.bpi.X", 0)


def test_legal_form_follows_the_jurisdiction_prefix() -> None:
    assert lei.legal_form("NL") == "B.V."
    assert lei.legal_form("DE") == "GmbH"
    assert lei.legal_form("GB") == "Ltd"
    assert lei.legal_form("FR") == "SAS"
    assert lei.legal_form("US-DE") == "Inc."
    assert lei.legal_form("IN") == "Ltd"
    assert lei.legal_form(None) == "Ltd"


def test_the_name_lists_hold_forty_words_each() -> None:
    assert len(lei.ADJECTIVES) == 40
    assert len(lei.NOUNS) == 40
    assert len(set(lei.ADJECTIVES)) == 40
    assert len(set(lei.NOUNS)) == 40


def test_a_base_name_is_adjective_noun_form_and_deterministic() -> None:
    name = lei.base_name(SEED, "sup.bpi.S0001", "NL")
    words = name.split(" ")
    assert len(words) == 3
    assert words[0] in lei.ADJECTIVES
    assert words[1] in lei.NOUNS
    assert words[2] == "B.V."
    assert name == lei.base_name(SEED, "sup.bpi.S0001", "NL")


def test_a_duplicate_name_gets_a_number_by_key_order() -> None:
    names = {"sup.bpi.B": "Atlas Trading Ltd", "sup.bpi.A": "Atlas Trading Ltd", "sup.bpi.C": "Z"}
    assert lei.dedupe_names(names) == {
        "sup.bpi.A": "Atlas Trading Ltd",
        "sup.bpi.B": "Atlas Trading Ltd 2",
        "sup.bpi.C": "Z",
    }


def test_child_groups_have_two_to_five_members_and_leave_no_lonely_child() -> None:
    children = [f"sup.bpi.C{i:03d}" for i in range(47)]
    groups, lonely = lei.group_children(SEED, children)
    assert lonely == []
    assert all(2 <= len(group) <= 5 for group in groups)
    assert sorted(member for group in groups for member in group) == sorted(children)


def test_child_groups_do_not_depend_on_input_order() -> None:
    children = [f"sup.bpi.C{i:03d}" for i in range(30)]
    assert lei.group_children(SEED, children) == lei.group_children(SEED, list(reversed(children)))


def test_a_single_child_is_reported_as_lonely() -> None:
    assert lei.group_children(SEED, ["sup.bpi.ONLY"]) == ([], ["sup.bpi.ONLY"])


def test_the_strata_follow_the_weights_within_two_points() -> None:
    suppliers = [f"sup.bpi.S{i:05d}" for i in range(10_000)]
    plan = lei.plan_strata(SEED, suppliers)
    counts = Counter(plan.stratum_of.values())
    shares = {name: counts[name] / len(suppliers) for name in lei.STRATA}
    assert abs(shares["plain"] - 0.50) < 0.02
    assert abs(shares["child"] - 0.20) < 0.02
    assert abs(shares["repex"] - 0.15) < 0.02
    assert abs(shares["lapsed"] - 0.10) < 0.02
    assert abs(shares["retired"] - 0.05) < 0.02


def test_every_child_points_at_a_parent_and_parents_are_plain() -> None:
    suppliers = [f"sup.bpi.S{i:04d}" for i in range(400)]
    plan = lei.plan_strata(SEED, suppliers)
    for key, stratum in plan.stratum_of.items():
        if stratum == "child":
            assert key in plan.parent_of
            assert plan.parent_of[key].startswith("parent|")
    parents = set(plan.parent_of.values())
    assert parents
    for parent in parents:
        assert plan.stratum_of.get(parent, "plain") == "plain"
