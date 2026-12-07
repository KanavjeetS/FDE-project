"""De-duplication tests (Phase 1, task 1.6): exact links, near-duplicate links, hard negatives."""

from __future__ import annotations

from ct_dataplane.dedup import (
    THRESHOLD,
    ExactIndex,
    Location,
    estimated_jaccard,
    facts,
    is_near_duplicate,
    minhash,
    near_duplicate_links,
)

HASH = "a" * 64
OTHER_HASH = "b" * 64


def _letters(i: int) -> str:
    """A letters-only word for index i, so no number ever hides in a word."""
    chars = []
    for _ in range(3):
        chars.append(chr(97 + i % 26))
        i //= 26
    return "".join(chars)


def _words(count: int, offset: int = 0) -> str:
    return " ".join(_letters(i + offset) for i in range(count))


def _location(uri: str, principals: tuple[str, ...]) -> Location:
    return Location(
        source_system="tabular",
        source_uri=uri,
        source_version=None,
        acl_principals=principals,
    )


def test_identical_content_at_two_locations_is_one_object_with_two_locations() -> None:
    index = ExactIndex()
    assert index.add(HASH, _location("east/orders.csv", ("group:east",))) is True
    assert index.add(HASH, _location("west/orders.csv", ("group:west",))) is False
    groups = index.duplicate_groups()
    assert set(groups) == {HASH}
    assert [loc.source_uri for loc in groups[HASH]] == ["east/orders.csv", "west/orders.csv"]


def test_each_location_keeps_its_own_acl() -> None:
    index = ExactIndex()
    index.add(HASH, _location("east/orders.csv", ("group:east",)))
    index.add(HASH, _location("hr/orders.csv", ("group:hr",)))
    acls = [loc.acl_principals for loc in index.locations(HASH)]
    assert acls == [("group:east",), ("group:hr",)]


def test_the_same_location_recorded_twice_is_not_a_second_location() -> None:
    index = ExactIndex()
    location = _location("east/orders.csv", ("group:east",))
    index.add(HASH, location)
    index.add(HASH, location)
    assert len(index.locations(HASH)) == 1
    assert index.duplicate_groups() == {}


def test_unrelated_content_is_not_grouped() -> None:
    index = ExactIndex()
    index.add(HASH, _location("a.csv", ("g",)))
    index.add(OTHER_HASH, _location("b.csv", ("g",)))
    assert index.duplicate_groups() == {}


def test_a_near_copy_with_one_word_changed_is_linked() -> None:
    base = _words(200)
    changed = " ".join([*base.split()[:100], "qqqqq", *base.split()[101:]])
    assert estimated_jaccard(minhash(base), minhash(changed)) >= THRESHOLD
    assert is_near_duplicate(base, changed)


def test_the_same_text_has_similarity_one() -> None:
    text = _words(120)
    assert estimated_jaccard(minhash(text), minhash(text)) == 1.0


def test_a_changed_number_blocks_the_link_even_when_the_text_is_alike() -> None:
    before = _words(100) + " net 30 days " + _words(100, offset=100)
    after = _words(100) + " net 60 days " + _words(100, offset=100)
    # The text is almost the same, so the similarity alone would link them.
    assert estimated_jaccard(minhash(before), minhash(after)) >= THRESHOLD
    assert facts(before) != facts(after)
    assert not is_near_duplicate(before, after)


def test_a_changed_date_blocks_the_link() -> None:
    before = _words(100) + " invoice dated 2026-11-02 " + _words(100, offset=100)
    after = _words(100) + " invoice dated 2026-11-03 " + _words(100, offset=100)
    assert estimated_jaccard(minhash(before), minhash(after)) >= THRESHOLD
    assert not is_near_duplicate(before, after)


def test_unrelated_texts_are_not_linked() -> None:
    left = _words(200)
    right = _words(200, offset=5000)
    assert not is_near_duplicate(left, right)


def test_near_duplicate_links_are_pairs_of_keys_in_sorted_order() -> None:
    base = _words(200)
    changed = " ".join([*base.split()[:100], "qqqqq", *base.split()[101:]])
    texts = {"doc-b": changed, "doc-a": base, "doc-c": _words(200, offset=9000)}
    assert near_duplicate_links(texts) == [("doc-a", "doc-b")]


def test_short_and_empty_texts_are_handled() -> None:
    assert is_near_duplicate("", "")
    assert not is_near_duplicate("alpha", "")
    assert is_near_duplicate("alpha beta", "alpha beta")
