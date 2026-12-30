"""Run only on an independently isolated QA snapshot. Emits one unsigned aggregate."""

import argparse
import re
import sys
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from receipt import (
    COHORTS,
    GOLD,
    HANDOFF,
    LANES,
    LIMIT,
    NEGATIVES,
    PROTOCOL,
    RULES,
    decode,
    encode,
    fields,
    fingerprint,
    read,
    require,
    sha,
    validate,
)

FILES = {
    "gold.jsonl",
    "groups.jsonl",
    "sources.json",
    "locations.json",
    "generator.bin",
    "seeds.json",
    "oracle.bin",
    "evaluator.bin",
    "acl.json",
    "clock.json",
    "grading.json",
    "adjudication.json",
    "isolation.json",
}
MAX_BYTES = 64 * 1024 * 1024


def normalize(value):
    require(isinstance(value, str) and len(value) <= 16_384, "invalid string")
    text = " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    require(
        text and not any(unicodedata.category(c) in {"Cf", "Cs"} for c in text),
        "invalid identifier",
    )
    return text


def unique_labels(values, allowed):
    require(isinstance(values, list) and len(values) <= len(allowed), "invalid labels")
    require(all(isinstance(v, str) and v in allowed for v in values), "unknown label")
    require(len(set(values)) == len(values), "repeated label")


def records(data):
    for n, line in enumerate(data.splitlines(), 1):
        require(n <= LIMIT and 0 < len(line) <= 256 * 1024, "record size")
        yield decode(line)


def group_names(case, meta):
    yield "family", normalize(case["source_family_id"])
    yield "question", fingerprint(meta["question_cluster"])
    for cluster in meta["entity_clusters"]:
        yield "entity", fingerprint(cluster)
    for related in meta["related_families"]:
        yield "family", normalize(related)


def catalog(folder, sources, seeds):
    """Check the content store. Never open paths supplied by the manifest."""
    require(folder.is_dir() and not folder.is_symlink(), "invalid blob directory")
    require(type(sources) is dict and type(seeds) is dict, "registry shape")
    require(2 <= len(sources) <= LIMIT and 3 <= len(seeds) <= LIMIT, "registry size")
    for identity, seed in seeds.items():
        require(
            isinstance(seed, str) and seed.strip() and token_of(seed) == identity,
            "invalid seed reference",
        )
    expected = set()
    size = 0
    result = {}
    for dataset, members in sources.items():
        require(isinstance(members, list) and 0 < len(members) <= LIMIT, "dataset size")
        for item in members:
            fingerprint(item)
            require(item not in expected and len(expected) < LIMIT, "duplicate source content")
            expected.add(item)
            raw = read(folder / item, MAX_BYTES)
            size += len(raw)
            require(size <= 2**31 and sha(raw) == item, "source bytes")
        require(dataset == sha(encode(sorted(members))), "dataset identity")
        result[dataset] = set(members)
    require({p.name for p in folder.iterdir()} == expected, "unexpected source object")
    return result


def token_of(value):
    return sha(value.encode("utf-8"))


def population(gold, groups, validator, catalog_entries, seed_entries):
    seen_ids, queries, owners = set(), set(), {}
    cohorts = dict.fromkeys(COHORTS, 0)
    primary = dict.fromkeys(LANES, 0)
    marginal = primary.copy()
    negatives = dict.fromkeys(NEGATIVES, 0)
    negative_count = 0
    datasets, seeds = set(), set()
    for case, meta in zip(records(gold), records(groups), strict=True):
        require(validator.is_valid(case), "invalid gold schema")
        fields(
            meta,
            (
                "case_id",
                "cohort",
                "entity_clusters",
                "related_families",
                "question_cluster",
                "dataset",
                "seed",
                "primary",
                "lanes",
                "negatives",
            ),
        )
        cohort = meta["cohort"]
        require(cohort in cohorts, "unknown cohort")
        required_split = "development" if cohort == "validation" else cohort
        require(case["split"] == required_split, "partition mismatch")
        require(meta["case_id"] == case["case_id"], "unpaired metadata")
        key, question = normalize(case["case_id"]), normalize(case["query"])
        require(key not in seen_ids and question not in queries, "duplicate case or question")
        seen_ids.add(key)
        queries.add(question)
        raters = [normalize(v) for v in case["labeler_ids"]]
        require(len(set(raters)) == len(raters) >= 2, "duplicate rater")
        fingerprint(case["adjudication_receipt"])
        # Check the timestamp even where jsonschema has no optional RFC3339 checker.
        when = case["as_of"]
        require(
            re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                r"(?:[.][0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})",
                when,
            ),
            "bad clock",
        )
        require(datetime.fromisoformat(when).tzinfo is not None, "naive clock")
        for dim in ("entity_clusters", "related_families"):
            require(isinstance(meta[dim], list) and len(meta[dim]) <= 256, "bad cluster list")
        for group in group_names(case, meta):
            require(owners.setdefault(group, cohort) == cohort, "partition leakage")
        cohorts[cohort] += 1
        dataset, seed = fingerprint(meta["dataset"]), fingerprint(meta["seed"])
        require(dataset in catalog_entries and seed in seed_entries, "unregistered lineage")
        for span in case["acceptable_evidence"]:
            require(span["tenant_id"] == case["tenant_id"], "foreign tenant")
            require(span["source_sha256"] in catalog_entries[dataset], "unregistered source")
        unique_labels(meta["lanes"], LANES)
        unique_labels(meta["negatives"], NEGATIVES)
        if cohort != "blind_release":
            require(
                meta["primary"] is None and not meta["lanes"] and not meta["negatives"],
                "blind labels outside release",
            )
            continue
        require(meta["primary"] in meta["lanes"], "missing primary")
        primary[meta["primary"]] += 1
        datasets.add(dataset)
        seeds.add(seed)
        for lane in meta["lanes"]:
            marginal[lane] += 1
        if meta["negatives"]:
            negative_count += 1
            for lane in meta["negatives"]:
                negatives[lane] += 1
    return {
        "cohorts": cohorts,
        "primary": primary,
        "marginal": marginal,
        "negative_cases": negative_count,
        "negative_lanes": negatives,
        "datasets": len(datasets),
        "seeds": len(seeds),
    }


def prepare(root, purpose):
    require(root.is_dir() and not root.is_symlink(), "invalid input directory")
    require(
        {path.name for path in root.iterdir()}
        == FILES
        | {
            "manifest.json",
            "gold.schema.json",
            "objects",
        },
        "snapshot membership",
    )
    schema = read(root / "gold.schema.json", 64 * 1024)
    require(sha(schema) == GOLD, "untrusted schema")
    validator = Draft202012Validator(decode(schema), format_checker=FormatChecker())
    manifest = read(root / "manifest.json", 8192)
    declared = decode(manifest)
    fields(declared, {"purpose", "artifacts"})
    require(declared["purpose"] == purpose, "snapshot purpose")
    entries = declared["artifacts"]
    fields(entries, FILES)
    for value in entries.values():
        fingerprint(value)
    require(len(set(entries.values())) == len(FILES), "duplicate artifact")
    inputs = {}
    for name in sorted(FILES):
        data = read(root / name, MAX_BYTES)
        require(sha(data) == fingerprint(entries[name]), "artifact drift")
        if name.endswith(".jsonl"):
            inputs[name] = data
        elif name.endswith(".json"):
            artifact = decode(data)
            require(isinstance(artifact, (dict, list)) and artifact, "empty metadata")
            if name in ("sources.json", "seeds.json"):
                inputs[name] = artifact
    sources = catalog(root / "objects", inputs["sources.json"], inputs["seeds.json"])
    result = population(
        inputs["gold.jsonl"], inputs["groups.jsonl"], validator, sources, inputs["seeds.json"]
    )
    receipt = {
        "protocol": PROTOCOL,
        "handoff": HANDOFF,
        "gold_schema": GOLD,
        "rules": RULES,
        "purpose": purpose,
        "created_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commitment": sha(manifest),
        **result,
    }
    validate(receipt, purpose)
    return encode(receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--custody", action="store_true", help="external custodian context only")
    args = parser.parse_args()
    try:
        data = prepare(args.snapshot, "custody" if args.custody else "rehearsal")
    except (OSError, ValueError, TypeError, RecursionError, OverflowError, KeyError):
        sys.exit("Snapshot rejected. No commitment. Review privately.")
    sys.stdout.buffer.write(data)


if __name__ == "__main__":
    main()
