"""Public E01 commitment verifier. No private dataset, candidate claims or signing API."""

import argparse
import hashlib
import json
import math
import os
import re
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PROTOCOL = "vaktavya.m1.census.v1"
HANDOFF = "f848d941e510d82368e89dbe445e8daeb9992df6121a290d780100222ad2fe7a"
GOLD = "a085ebfaf4e281f3ddf1e1bdd669f2b76389ad21f4d6ed85951e4fd890ede2a3"
RULES = "7b0645342dfdbeb7dd33285a173798595aed155b453872f8414b78ca083b6653"
COHORTS = {
    "development": 120,
    "validation": 60,
    "blind_release": 300,
    "judge_calibration": 1,
    "judge_holdout": 1,
}
LANES = {
    "multi_hop": 50,
    "structured": 60,
    "document": 60,
    "temporal": 40,
    "adversarial": 30,
    "acl": 40,
}
NEGATIVES = {"identity", "tenant", "consent", "version", "injection", "action", "format", "service"}
LIMIT = 100_000


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def fingerprint(value):
    require(isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value), "invalid digest")
    require(value != "0" * 64, "empty digest")
    return value


def read(path, maximum):
    # POSIX regular files only. The parent directory is the custodian's trusted snapshot.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= maximum, "file bounds")
        data = stream.read(maximum + 1)
        require(len(data) == info.st_size, "changed file")
        return data


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate key")
        result[key] = value
    return result


def reject_constant(_):
    raise ValueError("non-finite number")


def finite(value):
    number = float(value)
    require(math.isfinite(number), "non-finite number")
    return number


def decode(data):
    return json.loads(
        data.decode("utf-8"),
        object_pairs_hook=unique,
        parse_constant=reject_constant,
        parse_float=finite,
    )


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def fields(obj, names):
    require(type(obj) is dict and set(obj) == set(names), "unexpected fields")


def timestamp(value):
    require(
        isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value),
        "UTC timestamp",
    )
    return datetime.fromisoformat(value)


def counts(obj, minimums, maximum):
    fields(obj, minimums)
    for name, minimum in minimums.items():
        value = obj[name]
        require(type(value) is int and minimum <= value <= maximum, "census bounds")


def validate(row, purpose):
    fields(
        row,
        (
            "protocol",
            "handoff",
            "gold_schema",
            "rules",
            "purpose",
            "created_utc",
            "commitment",
            "cohorts",
            "primary",
            "marginal",
            "negative_cases",
            "negative_lanes",
            "datasets",
            "seeds",
        ),
    )
    require(row["protocol"] == PROTOCOL and row["handoff"] == HANDOFF, "wrong protocol")
    require(row["gold_schema"] == GOLD and row["rules"] == RULES, "wrong handoff contract")
    require(row["purpose"] == purpose and purpose in {"rehearsal", "custody"}, "wrong purpose")
    require(timestamp(row["created_utc"]) <= datetime.now(UTC), "future receipt")
    fingerprint(row["commitment"])
    cohorts = row["cohorts"]
    counts(cohorts, COHORTS, LIMIT)
    total = sum(cohorts.values())
    require(total <= LIMIT, "too many cases")
    require(cohorts["judge_calibration"] + cohorts["judge_holdout"] >= 200, "judge total")
    blind = cohorts["blind_release"]
    counts(row["marginal"], LANES, blind)
    counts(row["primary"], dict.fromkeys(LANES, 0), blind)
    require(sum(row["primary"].values()) == blind, "primary total")
    require(all(row["primary"][k] <= row["marginal"][k] for k in LANES), "lane contradiction")
    neg = row["negative_cases"]
    require(type(neg) is int and 100 <= neg <= blind, "negative count")
    counts(row["negative_lanes"], dict.fromkeys(NEGATIVES, 1), neg)
    require(sum(row["negative_lanes"].values()) >= neg, "negative coverage")
    for name, minimum in (("datasets", 2), ("seeds", 3)):
        require(type(row[name]) is int and minimum <= row[name] <= blind, "lineage count")


def verify(raw, signature, key, trusted_key_hash, trusted_receipt_hash, purpose):
    require(len(raw) <= 8192 and len(key) == 32 and len(signature) == 64, "size")
    require(sha(key) == fingerprint(trusted_key_hash), "untrusted public key")
    require(sha(raw) == fingerprint(trusted_receipt_hash), "unexpected commitment")
    Ed25519PublicKey.from_public_bytes(key).verify(signature, raw)
    row = decode(raw)
    validate(row, purpose)
    require(encode(row) == raw, "noncanonical receipt")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("signature", type=Path)
    parser.add_argument("public_key", type=Path)
    parser.add_argument("--key-sha256", required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--rehearsal", action="store_true")
    args = parser.parse_args()
    purpose = "rehearsal" if args.rehearsal else "custody"
    try:
        verify(
            read(args.receipt, 8192),
            read(args.signature, 64),
            read(args.public_key, 32),
            args.key_sha256,
            args.receipt_sha256,
            purpose,
        )
    except (InvalidSignature, ValueError, OSError, TypeError, OverflowError, RecursionError):
        sys.exit("Rejected public receipt. E01 remains unverified.")
    print(f"Verified {purpose} signature and aggregate constraints only. E01 remains unverified.")


if __name__ == "__main__":
    main()
