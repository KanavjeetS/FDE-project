"""Validate public receipt envelopes and check negative controls on copies."""

import argparse
import json
from copy import deepcopy
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from replay import BOOKS, HERE, REFS, ROOT, digest, verify

SCHEMA = ROOT / "contracts/vaktavya/v1/manifest.schema.json"


def mutations(receipt):
    for path, value in [
        (("ref",), "0" * 40),
        (("probe", "books", 0, 2), 77),
        (("tree",), None),
        (("locks",), None),
        (("load", "implementation_sha256"), None),
        (("load", "results", 0, "case"), "renamed"),
        (("fetch", 0), "PASS test_other"),
        (("probe", "r1", 0, 3), "10000"),
        (("exits", 0), False),
        (("probe", "vectors"), [receipt["probe"]["vectors"][0]] * 65),
        (("probe", "vectors", 0), ["R1", "null pair", None, None]),
    ]:
        altered = deepcopy(receipt)
        target = altered
        for field in path[:-1]:
            target = target[field]
        if value is None:
            del target[path[-1]]
        else:
            target[path[-1]] = value
        yield path, altered


def check(folder):
    schema = json.loads(SCHEMA.read_bytes())
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    tools = {n: digest((HERE / n).read_bytes()) for n in ("replay.py", "public_probe.py")}
    for label in REFS:
        starts = set()
        for index in (1, 2):
            file = folder / f"{label}-{index}.json"
            row = json.loads(file.read_bytes())
            validator.validate(row)
            if row["tools"] != tools or row["iteration"] != index or row["fixtures"] != BOOKS:
                raise ValueError("unexpected diagnostic envelope")
            if row["started"] in starts:
                raise ValueError("duplicated run start")
            starts.add(row["started"])
            verify(label, row["evidence"])
            rejected = 0
            for path, altered in mutations(row["evidence"]):
                try:
                    verify(label, altered)
                except ValueError:
                    rejected += 1
                else:
                    raise ValueError(f"accepted mutation at {path}")
            if rejected != 11:
                raise ValueError("incomplete negative controls")
            print(file.name, "schema and baseline verified, 11/11 mutations rejected")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    check(cli.parse_args().folder)
